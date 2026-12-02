# 变更记录

## 2026-12-02 — 验证部平台卡片收紧到验证部角色（Mac 已启用，Linux 未改）

用户发现只分配了排班经理（ATTENDANCE_MANAGER）的账号仍能看到「验证部平台」卡片，确认验证部人员 QV 角色已分配后要求收紧。`apps.ts` 中 qv 卡片 `requires` 由 `'authenticated'` 改为 `['QV_ADMIN','QV_ENGINEER','QV_REVIEWER','QV_VIEWER']`（SYS_ADMIN 沿用全可见）；同时在验证部平台 `backend/.env` 写入同四个角色的 `QV_ALLOWED_ROLES`，后端真正拦截，卡片只是体验层。其他卡片、会话母本和 nginx 未改动，文件中原有未提交改动保留。

验证：以真实 `canAccess` + 注册表做六类身份检查通过（仅排班经理/仅人事不可见，QV 角色、QV+排班经理、SYS_ADMIN 可见，无角色不可见）；TypeScript/Vite 构建通过，5100 实际返回的主脚本与本地构建一致且含新规则；验证部平台 147 项测试通过，重启后经 5100 健康 200、匿名业务 401。改前已备份 apps.ts 与旧 dist（`.local-backups/20261202-qv-roles/`，仅本地，已加入 .git/info/exclude）。未 commit/push，Linux 未操作。

## 2026-12-02 — 人事管理本机接入

按用户要求注册 /hr/ 人事入口，增加 team 图标和 8035/5135 代理。HR_SPECIALIST / ATTENDANCE_MANAGER 可见，SYS_ADMIN 沿用既有规则；角色显隐不替代 HR 后端鉴权。真实管理员同源 HR 名册和审计查询验收后，磁贴启用 live 并标为试用。既有应用顺序、会话母本和其他代理未调整。

pnpm frozen-lockfile 安装、TypeScript/Vite 构建通过，六类身份可见性检查通过；nginx -t 与本机平滑 reload 完成，HR 页面/静态资源/健康 200，匿名业务 401。本机 MDM 已另获授权完成备份恢复验证及版本修复。人事角色已建立，首个人事账号由用户自行创建账号/密码并分配 HR_SPECIALIST；未 commit/push，Linux 未操作。原有 cmab-hub.mac.conf 未提交改动保留。

## 2026-10-11 — 运维磁贴前移

用户要求将已完成的运维看板放到第一行第二个，并检查 Mac/GitHub/Linux 同步。注册表中 ops 紧随 MDM，其余应用保持相对顺序；仅 SYS_ADMIN 可见，响应式与权限过滤逻辑不变。更新既有设计方案说明。未修改监控业务代码、数据或调度。

验证：Hub TypeScript 检查及 Vite 构建通过；构建有既有包体积提示。发布前 Hub 与 monitor 的 Mac/GitHub/Linux 完整 SHA 一致、工作区干净。Mac monitor 为模拟预览，Linux 为真实监控。Hub 排序改动将按 commit/push → Linux 既有部署脚本发布，最终版本和服务构建核验以本次交付报告为准。
