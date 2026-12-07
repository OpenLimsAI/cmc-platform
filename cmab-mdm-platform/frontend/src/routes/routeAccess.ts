import type { UserAdminScope } from '@/stores/authStore';

export interface RouteAccessRule {
  permission?: string;
  anyRead?: boolean;
  userAdmin?: boolean;
  sysAdminOnly?: boolean;
}

export interface RouteAccessSubject {
  isAdmin: boolean;
  hasPermission: (perm: string) => boolean;
  hasAnyReadPermission: () => boolean;
  userAdminScope: UserAdminScope;
}

/**
 * 判断当前登录用户是否允许进入受保护页面；不通过时返回安全落点路径。
 * 后端接口仍以独立鉴权为权威，前端守卫用于阻止无权账号进入管理/业务空壳页或误渲染操作按钮。
 */
export function resolveRouteFallback(
  subject: RouteAccessSubject,
  rule: RouteAccessRule,
): string | null {
  if (subject.isAdmin) return null;

  if (rule.sysAdminOnly) {
    return subject.userAdminScope === 'department' ? '/admin/users' : '/';
  }

  if (rule.userAdmin) {
    return subject.userAdminScope ? null : '/';
  }

  if (rule.anyRead) {
    return subject.hasAnyReadPermission() ? null : '/';
  }

  if (rule.permission) {
    if (subject.hasPermission(rule.permission)) return null;
    // 部门管理员访问全公司系统管理页时回到本部门用户页，其余无权账号统一回首页分流（普通下游账号落个人中心）
    return subject.userAdminScope === 'department' ? '/admin/users' : '/';
  }

  return null;
}
