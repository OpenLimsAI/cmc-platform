import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { buildSync } = require(createRequire(require.resolve('vite')).resolve('esbuild'));
const frontendRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const target = '/tmp/mdm-route-access-tests';
mkdirSync(target, { recursive: true });

const outfile = `${target}/route-access.mjs`;
buildSync({
  entryPoints: [resolve(frontendRoot, 'src/routes/routeAccess.ts')],
  outfile,
  bundle: true,
  platform: 'node',
  format: 'esm',
  alias: { '@': resolve(frontendRoot, 'src') },
  logLevel: 'silent',
});
const { resolveRouteFallback } = await import(outfile);

function subject(opts) {
  const perms = new Set(opts.permissions ?? []);
  const isAdmin = Boolean(opts.isAdmin);
  return {
    isAdmin,
    hasPermission: (p) => isAdmin || perms.has(p),
    hasAnyReadPermission: () =>
      isAdmin ||
      ['substance:read', 'project:read', 'asset:read', 'material:read', 'equipment:read', 'target:read'].some((p) =>
        perms.has(p),
      ),
    userAdminScope: opts.userAdminScope ?? null,
  };
}

test('downstream-only HR_DIRECTOR (0 MDM perms) is blocked from admin and domain routes', () => {
  const hrDirector = subject({ permissions: [], userAdminScope: null });
  assert.equal(resolveRouteFallback(hrDirector, { userAdmin: true }), '/');
  assert.equal(resolveRouteFallback(hrDirector, { permission: 'role:manage' }), '/');
  assert.equal(resolveRouteFallback(hrDirector, { permission: 'audit:read' }), '/');
  assert.equal(resolveRouteFallback(hrDirector, { permission: 'system:config' }), '/');
  assert.equal(resolveRouteFallback(hrDirector, { anyRead: true }), '/');
  assert.equal(resolveRouteFallback(hrDirector, { permission: 'substance:read' }), '/');
});

test('DEPT_ADMIN can access /admin/users but redirects back to /admin/users from full-admin routes', () => {
  const deptAdmin = subject({ permissions: [], userAdminScope: 'department' });
  assert.equal(resolveRouteFallback(deptAdmin, { userAdmin: true }), null);
  assert.equal(resolveRouteFallback(deptAdmin, { permission: 'role:manage' }), '/admin/users');
  assert.equal(resolveRouteFallback(deptAdmin, { permission: 'system:config' }), '/admin/users');
  assert.equal(resolveRouteFallback(deptAdmin, { anyRead: true }), '/');
});

test('SYS_ADMIN can access all routes', () => {
  const sysAdmin = subject({ isAdmin: true, userAdminScope: 'all' });
  assert.equal(resolveRouteFallback(sysAdmin, { userAdmin: true }), null);
  assert.equal(resolveRouteFallback(sysAdmin, { permission: 'role:manage' }), null);
  assert.equal(resolveRouteFallback(sysAdmin, { permission: 'audit:read' }), null);
  assert.equal(resolveRouteFallback(sysAdmin, { permission: 'system:config' }), null);
  assert.equal(resolveRouteFallback(sysAdmin, { anyRead: true }), null);
});

test('read-only MDM user can access dashboard and allowed domain read, but not create or admin', () => {
  const reader = subject({ permissions: ['project:read'], userAdminScope: null });
  assert.equal(resolveRouteFallback(reader, { anyRead: true }), null);
  assert.equal(resolveRouteFallback(reader, { permission: 'project:read' }), null);
  assert.equal(resolveRouteFallback(reader, { permission: 'project:create' }), '/');
  assert.equal(resolveRouteFallback(reader, { permission: 'substance:read' }), '/');
  assert.equal(resolveRouteFallback(reader, { userAdmin: true }), '/');
});

test('sysAdminOnly routes (e.g. /admin/login-history) allow only SYS_ADMIN', () => {
  const sysAdmin = subject({ isAdmin: true, userAdminScope: 'all' });
  const auditor = subject({ permissions: ['audit:read', 'user:manage', 'system:config'], userAdminScope: 'all' });
  const deptAdmin = subject({ permissions: [], userAdminScope: 'department' });
  assert.equal(resolveRouteFallback(sysAdmin, { sysAdminOnly: true }), null);
  assert.equal(resolveRouteFallback(auditor, { sysAdminOnly: true }), '/');
  assert.equal(resolveRouteFallback(deptAdmin, { sysAdminOnly: true }), '/admin/users');
});
