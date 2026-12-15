// Workspaces and their screens. Everyone signed in can look; buttons follow the role's permissions.
export const SPACES = [
  { key: 'planning', label: 'Planning', color: '#b79bff', pages: [
    ['inputs', 'Monthly inputs'], ['plan', 'Production plan'], ['shortage', 'FG-wise shortage'], ['materials', 'Material plan'],
  ] },
  { key: 'warehouse', label: 'Warehouse', color: '#4fd1b8', pages: [
    ['stock', 'Plant stock'], ['inward', 'Material inward'], ['fg', 'Finished goods'], ['dispatch', 'Dispatch'],
  ] },
  { key: 'production', label: 'Production', color: '#ffc266', pages: [
    ['overview', 'Start batches'], ['wip', 'Work in progress'], ['release', 'Barcode & release'],
  ] },
  { key: 'sales', label: 'Sales', color: '#ff8a7a', pages: [
    ['availability', 'Availability'], ['bookings', 'Holds & bookings'], ['orders', 'Orders & POs'],
  ] },
  { key: 'admin', label: 'Admin', color: '#8fb8ff', pages: [
    ['dashboard', 'Dashboard'], ['team', 'Team', 'admin'], ['dms', 'DMS link'], ['settings', 'Settings'], ['activity', 'Activity'],
  ] },
]

export const HOME = {
  admin: '/admin/dashboard', planning: '/planning/inputs', warehouse: '/warehouse/stock',
  production: '/production/overview', sales: '/sales/availability', viewer: '/admin/dashboard',
}

export const ROLE_LABEL = {
  admin: 'Admin', planning: 'Planning', warehouse: 'Warehouse', production: 'Production', sales: 'Sales', viewer: 'Viewer',
}
