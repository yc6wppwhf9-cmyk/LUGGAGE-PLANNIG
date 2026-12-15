import { Navigate, Route, Routes } from 'react-router-dom'
import { useAuth } from './auth'
import Layout from './Layout'
import { HOME } from './nav'
import { LiveProvider, UiProvider } from './ui'
import Login from './pages/Login'
import * as Planning from './pages/planning'
import * as Warehouse from './pages/warehouse'
import * as Production from './pages/production'
import * as Sales from './pages/sales'
import * as Admin from './pages/admin'

export default function App() {
  const { user } = useAuth()
  if (user === undefined) return <div className="loading">Loading…</div>
  if (!user) return <Login />
  return (
    <LiveProvider>
      <UiProvider>
        <Layout>
          <Routes>
            <Route path="/planning/inputs" element={<Planning.Inputs />} />
            <Route path="/planning/plan" element={<Planning.Plan />} />
            <Route path="/planning/shortage" element={<Planning.Shortage />} />
            <Route path="/planning/materials" element={<Planning.Materials />} />
            <Route path="/warehouse/stock" element={<Warehouse.Stock />} />
            <Route path="/warehouse/inward" element={<Warehouse.Inward />} />
            <Route path="/warehouse/fg" element={<Warehouse.Finished />} />
            <Route path="/warehouse/dispatch" element={<Warehouse.Dispatch />} />
            <Route path="/production/overview" element={<Production.Start />} />
            <Route path="/production/wip" element={<Production.Wip />} />
            <Route path="/production/release" element={<Production.Release />} />
            <Route path="/sales/availability" element={<Sales.Availability />} />
            <Route path="/sales/bookings" element={<Sales.Bookings />} />
            <Route path="/sales/orders" element={<Sales.Orders />} />
            <Route path="/admin/dashboard" element={<Admin.Dashboard />} />
            {user.role === 'admin' && <Route path="/admin/team" element={<Admin.Team />} />}
            <Route path="/admin/dms" element={<Admin.Dms />} />
            <Route path="/admin/settings" element={<Admin.Settings />} />
            <Route path="/admin/activity" element={<Admin.Activity />} />
            <Route path="*" element={<Navigate to={HOME[user.role] || '/admin/dashboard'} replace />} />
          </Routes>
        </Layout>
      </UiProvider>
    </LiveProvider>
  )
}
