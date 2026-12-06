import { Alert, Button, Descriptions, Space, Spin } from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { pmLinksApi } from '@/api/pmLinks';

const statusText = {
  unlinked: '尚未同步至 PM',
  verified: '已自动同步 · PM 状态正常',
  inactive: '已同步 · PM 项目已完成或归档',
  missing: 'PM 项目不存在或无权访问',
  not_configured: 'PM 自动同步服务尚未配置',
  unavailable: 'PM 服务暂时不可达，可稍后点击立即同步',
};

export function ProjectPMLinkTab({ projectCode }: { projectCode: string }) {
  const cache = useQueryClient();
  const queryKey = ['project-pm-link', projectCode];
  const query = useQuery({ queryKey, queryFn: () => pmLinksApi.get(projectCode), retry: false });
  const sync = useMutation({
    mutationFn: () => pmLinksApi.sync(projectCode),
    onSuccess: (data) => {
      cache.setQueryData(queryKey, data);
    },
  });

  if (query.isLoading) return <Spin />;
  if (!query.data) {
    return (
      <Alert
        type="error"
        message="无法读取 PM 自动同步状态，请确认权限或服务连接后重试"
        action={<Button onClick={() => { void query.refetch(); }}>重试</Button>}
      />
    );
  }

  const { link, remote_status: remoteStatus, reference, pm_url: pmUrl } = query.data;

  return (
    <Space direction="vertical" style={{ width: '100%' }} size="large">
      <Alert
        type="info"
        showIcon
        message="主数据唯一建项与单向治理规则"
        description="所有项目均在本模块（主数据管理）统一创建，基础登记字段仅可在本模块修改并自动同步至项目管理（PM）；负责人、研发产品类型、阶段、预算与 WBS 任务树请在 PM「修改项目」中补充。"
      />
      {link ? (
        <>
          <Alert
            type={remoteStatus === 'verified' ? 'success' : remoteStatus === 'inactive' ? 'info' : 'warning'}
            showIcon
            message={statusText[remoteStatus]}
            description="本登记项目与项目管理（PM）保持严格一对一绑定，修改名称或变更状态时自动同步。"
          />
          <Descriptions
            bordered
            column={1}
            items={[
              { key: 'code', label: '项目编码（MDM / PM 统一）', children: reference?.code ?? link.pm_project_code },
              { key: 'name', label: '项目名称（MDM 主控）', children: reference?.name ?? link.pm_project_name },
              { key: 'id', label: 'PM 执行项目 ID', children: link.pm_project_id },
              { key: 'status', label: 'PM 当前状态', children: reference?.status ?? '待核验' },
              { key: 'verified', label: '最近同步 / 核验时间', children: link.verified_at },
            ]}
          />
          <Space wrap>
            {pmUrl && (
              <Button type="primary" href={pmUrl} target="_blank" rel="noopener noreferrer">
                打开 PM 执行项目（补充计划与信息）
              </Button>
            )}
            <Button onClick={() => sync.mutate()} loading={sync.isPending}>
              立即同步至 PM
            </Button>
            <Button onClick={() => { void query.refetch(); }} loading={query.isFetching}>
              刷新状态
            </Button>
          </Space>
          {sync.isError && (
            <Alert type="warning" showIcon message="本次同步未完成，请稍后重试。" />
          )}
        </>
      ) : (
        <Space direction="vertical" style={{ width: '100%' }}>
          <Alert
            type="warning"
            showIcon
            message={statusText[remoteStatus]}
            description="当前项目尚未完成 PM 同步记录，可点击下方按钮立即同步并建立一对一绑定。"
          />
          <Space>
            <Button type="primary" onClick={() => sync.mutate()} loading={sync.isPending}>
              立即同步至 PM
            </Button>
            <Button onClick={() => { void query.refetch(); }} loading={query.isFetching}>
              刷新状态
            </Button>
          </Space>
          {sync.isError && (
            <Alert type="error" showIcon message="同步失败，请检查 PM 自动同步服务配置后重试。" />
          )}
        </Space>
      )}
    </Space>
  );
}
