import { Tabs } from 'antd';
import { useLocation, useNavigate } from 'react-router-dom';
import { useAuthStore } from '@/stores/authStore';

const TAB_ITEMS: Array<{
  key: string;
  label: string;
  userAdmin?: boolean;
  permission?: string;
  sysAdminOnly?: boolean;
}> = [
  { key: '/admin/users', label: '用户', userAdmin: true },
  { key: '/admin/roles', label: '角色', permission: 'role:manage' },
  { key: '/admin/permissions', label: '权限', permission: 'role:manage' },
  { key: '/admin/audit-logs', label: '审计日志', permission: 'audit:read' },
  { key: '/admin/signatures', label: '电子签名', permission: 'audit:read' },
  { key: '/admin/login-history', label: '登录记录', sysAdminOnly: true },
  { key: '/admin/session-policy', label: '会话策略', permission: 'system:config' },
  { key: '/admin/dept-admin-policy', label: '部门管理员', permission: 'system:config' },
];

export function AdminTabs() {
  const location = useLocation();
  const navigate = useNavigate();
  const isAdmin = useAuthStore((s) => s.isAdmin);
  const userAdminScope = useAuthStore((s) => s.userAdminScope);
  const hasPermission = useAuthStore((s) => s.hasPermission);
  const items = TAB_ITEMS.filter((t) =>
    t.sysAdminOnly
      ? isAdmin
      : t.userAdmin
        ? userAdminScope !== null
        : t.permission
          ? hasPermission(t.permission)
          : false,
  ).map(({ key, label }) => ({ key, label }));

  const activeKey =
    items.find((t) => location.pathname.startsWith(t.key))?.key ?? items[0]?.key ?? '/admin/users';

  return (
    <Tabs
      activeKey={activeKey}
      onChange={(key) => navigate(key)}
      items={items}
      style={{ marginBottom: 16 }}
    />
  );
}
