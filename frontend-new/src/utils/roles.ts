export type UserRole = 'SUPERADMIN' | 'ADMIN' | 'USER';

export function normalizeRole(role?: string | null): string {
  return String(role ?? '').trim().toUpperCase();
}

export function isAdminRole(role?: string | null): boolean {
  const normalized = normalizeRole(role);
  return normalized === 'ADMIN' || normalized === 'SUPERADMIN';
}

export function isSuperAdminRole(role?: string | null): boolean {
  return normalizeRole(role) === 'SUPERADMIN';
}

export function formatRoleLabel(role?: string | null): string {
  const normalized = normalizeRole(role);
  if (normalized === 'SUPERADMIN') return 'Superadmin';
  if (normalized === 'ADMIN') return 'Admin';
  return 'User';
}
