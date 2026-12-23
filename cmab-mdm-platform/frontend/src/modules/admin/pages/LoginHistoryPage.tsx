import { useState } from 'react';
import {
  Breadcrumb,
  Button,
  Card,
  DatePicker,
  Input,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { ReloadOutlined, SafetyCertificateOutlined, SearchOutlined } from '@ant-design/icons';
import type { Dayjs } from 'dayjs';
import { useQuery } from '@tanstack/react-query';
import { adminLoginHistoryApi } from '@/api/admin';
import type { AdminLoginHistoryItem, AdminLoginHistoryQuery } from '@/api/types';
import { TimeDisplay } from '@/shared/components/TimeDisplay';
import { AdminTabs } from '../components/AdminTabs';

const { Title, Text } = Typography;
const { RangePicker } = DatePicker;

export function LoginHistoryPage() {
  const [searchInput, setSearchInput] = useState('');
  const [query, setQuery] = useState<AdminLoginHistoryQuery>({ page: 1, page_size: 30 });
  const [dateRange, setDateRange] = useState<[Dayjs | null, Dayjs | null] | null>(null);

  const listQuery = useQuery({
    queryKey: ['admin-login-history', query],
    queryFn: () => adminLoginHistoryApi.list(query),
  });

  const handleSearch = (val: string) => {
    setQuery((prev) => ({ ...prev, q: val.trim() || undefined, page: 1 }));
  };

  const handleRangeChange = (dates: [Dayjs | null, Dayjs | null] | null) => {
    setDateRange(dates);
    setQuery((prev) => ({
      ...prev,
      date_from: dates?.[0] ? dates[0].format('YYYY-MM-DD') : undefined,
      date_to: dates?.[1] ? dates[1].format('YYYY-MM-DD') : undefined,
      page: 1,
    }));
  };

  const columns = [
    {
      title: '登录时间',
      dataIndex: 'login_at',
      width: 175,
      render: (val: string) => <TimeDisplay value={val} />,
    },
    {
      title: '工号',
      dataIndex: 'username_input',
      width: 110,
      render: (val: string) => <Text code>{val}</Text>,
    },
    {
      title: '姓名 / 部门',
      key: 'user',
      width: 170,
      render: (_: unknown, row: AdminLoginHistoryItem) => (
        <div>
          <div>{row.full_name || '—'}</div>
          {row.department && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {row.department}
            </Text>
          )}
        </div>
      ),
    },
    {
      title: '登录结果',
      dataIndex: 'success',
      width: 150,
      render: (ok: boolean, row: AdminLoginHistoryItem) =>
        ok ? (
          <Tag color="green">成功</Tag>
        ) : (
          <Space size={4} wrap>
            <Tag color="red">失败</Tag>
            {row.failure_reason && (
              <Text type="secondary" style={{ fontSize: 12 }}>
                {row.failure_reason}
              </Text>
            )}
          </Space>
        ),
    },
    {
      title: '登录 IP',
      dataIndex: 'ip_address',
      width: 140,
      render: (val: string | null | undefined) => val || '—',
    },
    {
      title: '操作系统',
      dataIndex: 'os',
      width: 155,
      render: (val: string, row: AdminLoginHistoryItem) =>
        row.user_agent ? (
          <Tooltip title={row.user_agent}>
            <span>{val}</span>
          </Tooltip>
        ) : (
          val
        ),
    },
    {
      title: '浏览器',
      dataIndex: 'browser',
      width: 165,
      render: (val: string, row: AdminLoginHistoryItem) =>
        row.user_agent ? (
          <Tooltip title={row.user_agent}>
            <span>{val}</span>
          </Tooltip>
        ) : (
          val
        ),
    },
  ];

  return (
    <div>
      <Breadcrumb style={{ marginBottom: 12 }} items={[{ title: '系统管理' }, { title: '登录记录' }]} />
      <AdminTabs />

      <Card>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 12,
            marginBottom: 16,
          }}
        >
          <Space>
            <SafetyCertificateOutlined style={{ fontSize: 18, color: '#1677ff' }} />
            <Title level={4} style={{ margin: 0 }}>
              全员登录记录
            </Title>
            <Tag color="blue">仅系统管理员可见</Tag>
          </Space>
          <Button icon={<ReloadOutlined />} onClick={() => listQuery.refetch()}>
            刷新
          </Button>
        </div>

        <Space wrap style={{ marginBottom: 16 }}>
          <Input
            placeholder="搜索工号 / 姓名 / IP"
            prefix={<SearchOutlined />}
            allowClear
            value={searchInput}
            onChange={(e) => {
              setSearchInput(e.target.value);
              if (!e.target.value) handleSearch('');
            }}
            onPressEnter={() => handleSearch(searchInput)}
            style={{ width: 220 }}
          />
          <Select<string>
            allowClear
            placeholder="登录结果"
            style={{ width: 130 }}
            value={query.success === undefined ? undefined : query.success ? 'true' : 'false'}
            options={[
              { value: 'true', label: '登录成功' },
              { value: 'false', label: '登录失败' },
            ]}
            onChange={(val) =>
              setQuery((prev) => ({
                ...prev,
                success: val === undefined ? undefined : val === 'true',
                page: 1,
              }))
            }
          />
          <RangePicker
            value={dateRange}
            onChange={handleRangeChange}
            placeholder={['开始日期', '结束日期']}
          />
          <Button type="primary" onClick={() => handleSearch(searchInput)}>
            查询
          </Button>
        </Space>

        <Table<AdminLoginHistoryItem>
          rowKey="login_id"
          size="small"
          loading={listQuery.isLoading}
          dataSource={listQuery.data?.items ?? []}
          columns={columns}
          scroll={{ x: 960 }}
          pagination={{
            current: query.page ?? 1,
            pageSize: query.page_size ?? 30,
            total: listQuery.data?.pagination.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: [20, 30, 50, 100],
            showTotal: (t) => `共 ${t} 条登录记录`,
            onChange: (page, page_size) => setQuery((prev) => ({ ...prev, page, page_size })),
          }}
        />
      </Card>
    </div>
  );
}
