import hmac
from datetime import timedelta

import bcrypt
from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import select, update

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
    except (JWTError, KeyError, ValueError):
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
