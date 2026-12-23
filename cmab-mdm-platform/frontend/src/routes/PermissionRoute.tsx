import { Navigate, Outlet } from 'react-router-dom';
import { useAuthStore } from '@/stores/authStore';
import { resolveRouteFallback, type RouteAccessRule } from './routeAccess';

export function PermissionRoute({ permission, anyRead, userAdmin, sysAdminOnly }: RouteAccessRule) {
  const isAdmin = useAuthStore((s) => s.isAdmin);
  const hasPermission = useAuthStore((s) => s.hasPermission);
  const hasAnyReadPermission = useAuthStore((s) => s.hasAnyReadPermission);
  const userAdminScope = useAuthStore((s) => s.userAdminScope);

  const fallback = resolveRouteFallback(
    { isAdmin, hasPermission, hasAnyReadPermission, userAdminScope },
    { permission, anyRead, userAdmin, sysAdminOnly },
  );
  if (fallback) return <Navigate to={fallback} replace />;
  return <Outlet />;
}
