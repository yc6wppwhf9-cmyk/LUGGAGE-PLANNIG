import hmac
from datetime import timedelta

import bcrypt
import jwt
from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, func, insert, select, text, update
from starlette.concurrency import run_in_threadpool

from . import config, db as T

bearer = HTTPBearer(auto_error=False)

# Which teams may do what. Admin may do everything; everyone signed in may look.
CAN = {
    'upload_plan': {'planning'},
    'send_plan': {'planning'},
    'request_material': {'planning'},
    'upload_stock': {'warehouse'},
    'move_material': {'warehouse'},
    'dispatch': {'warehouse'},
    'produce': {'production'},
    'book': {'sales'},
    'admin': set(),
}


def hash_pw(p):
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()


def check_pw(p, h):
    try:
        return bcrypt.checkpw(p.encode(), h.encode())
    except ValueError:
        return False


# Checked when the email is unknown, so the reply takes as long as for a real account
_NOBODY = hash_pw('nobody')


async def sign_in(email, password):
    """The user, or an HTTP error. Every try is counted before the password is checked, so many tries
    sent at once cannot slip past the limit. The count is in the database: it holds across servers and
    restarts. Unknown emails are counted too, so the limit does not reveal who has an account."""
    email = email.strip().lower()
    since = T.now() - timedelta(minutes=config.LOGIN_WINDOW_MIN)
    a = T.login_attempts
    async with T.engine.begin() as c:
        await c.execute(text('SELECT pg_advisory_xact_lock(424243, hashtext(:e))'), {'e': email})
        await c.execute(delete(a).where(a.c.at < since))
        n = (await c.execute(select(func.count()).select_from(a).where(a.c.email == email))).scalar_one()
        if n < config.LOGIN_TRIES:
            await c.execute(insert(a).values(email=email, at=T.now()))
        u = await T.one(c, select(T.users).where(T.users.c.email == email))
    if n >= config.LOGIN_TRIES:
        raise HTTPException(429, f'Too many wrong passwords. Try again in {config.LOGIN_WINDOW_MIN} minutes, '
                                 'or ask an admin to set a new password.')
    good = await run_in_threadpool(check_pw, password, u['password_hash'] if u else _NOBODY)
    if not u or not good:
        raise HTTPException(401, 'Wrong email or password.')
    await clear_attempts(email)
    if not u['active']:
        raise HTTPException(401, 'This account is switched off. Ask an admin.')
    return u


async def clear_attempts(email):
    async with T.engine.begin() as c:
        await c.execute(delete(T.login_attempts).where(T.login_attempts.c.email == email))


def token_for(user):
    exp = T.now() + timedelta(hours=config.TOKEN_HOURS)
    return jwt.encode({'sub': str(user['id']), 'exp': exp}, config.SECRET_KEY, algorithm=config.ALGORITHM)


def public(u):
    return {'id': u['id'], 'name': u['name'], 'email': u['email'], 'role': u['role'], 'plant': u['plant'],
            'active': u['active'], 'last_seen': u['last_seen'],
            'can': sorted(a for a in CAN if u['role'] == 'admin' or u['role'] in CAN[a])}


async def current_user(cred: HTTPAuthorizationCredentials = Depends(bearer)):
    if not cred:
        raise HTTPException(401, 'Sign in to continue.')
    try:
        uid = int(jwt.decode(cred.credentials, config.SECRET_KEY, algorithms=[config.ALGORITHM])['sub'])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(401, 'Your session has ended. Sign in again.')
    async with T.engine.begin() as c:
        u = await T.one(c, select(T.users).where(T.users.c.id == uid))
        if not u or not u['active']:
            raise HTTPException(401, 'This account is switched off.')
        await c.execute(update(T.users).where(T.users.c.id == uid).values(last_seen=T.now()))
    return u


def allowed(user, action):
    return user['role'] == 'admin' or user['role'] in CAN[action]


def need(action):
    async def dep(user=Depends(current_user)):
        if not allowed(user, action):
            raise HTTPException(403, f'Your role ({user["role"]}) cannot do this.')
        return user
    return dep


async def dms_key(x_luggage_key: str = Header(default='')):
    if not config.DMS_KEY or not hmac.compare_digest(x_luggage_key.encode(), config.DMS_KEY.encode()):
        raise HTTPException(401, 'Bad or missing X-Luggage-Key.')
    return True
