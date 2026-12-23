"use client"
// 检验员工作台（V1 评价体系）：4 张主卡片（在手任务、本月完成标准工时、日均标准工时、个人检验速度分位）
// + 2 项辅助指标（检验周期 P90 及慢件数、任务消化率）+ 在手清单 + 趋势图
// 口径见 docs/tester_evaluation_spec.md §8 与 docs/tester_workbench.md
export const dynamic = "force-dynamic"
import { useEffect, useMemo, useRef, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import dayjs from "dayjs"
import ReactECharts from "echarts-for-react"
import {
  fetchTesterList,
  fetchTesterMonthly,
  fetchTesterSummary,
  fetchTesterTasks,
  formatApiError,
  trackUiEvent,
  type TesterTaskItem,
} from "@/lib/api"
import { getUser } from "@/lib/auth"
import { downloadCSV } from "@/lib/utils"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"

type TaskFilter = "all" | "inprogress" | "over" | "soon" | "unauthorized"
type ViewMode = "test" | "sample"

const FILTERS: { key: TaskFilter; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "inprogress", label: "本人待检" },
  { key: "over", label: "已超时限" },
  { key: "soon", label: "即将超时限" },
  { key: "unauthorized", label: "检毕待授权" },
]

const fmtDate = (v: string | null) => (v ? dayjs(v).format("YYYY-MM-DD") : "—")
const fmtPct = (v: number | null) => (v != null ? `${(v * 100).toFixed(0)}%` : "—")

function bucketBadge(b: TesterTaskItem["bucket"]) {
  return b === "unauthorized" ? (
    <span className="px-1.5 py-0.5 text-xs rounded bg-blue-100 text-blue-700 whitespace-nowrap">检毕待授权</span>
  ) : (
    <span className="px-1.5 py-0.5 text-xs rounded bg-yellow-100 text-yellow-700 whitespace-nowrap">本人待检</span>
  )
}

function remainingCell(t: { remaining_biz_days: number; is_over_target: boolean; is_due_soon: boolean }) {
  if (t.is_over_target)
    return <span className="font-semibold text-red-600">超 {-t.remaining_biz_days} 天</span>
  if (t.is_due_soon)
    return <span className="font-semibold text-amber-600">{t.remaining_biz_days} 天</span>
  return <span className="text-gray-700">{t.remaining_biz_days} 天</span>
}

const rowClass = (over: boolean, soon: boolean) =>
  over ? "bg-red-50 hover:bg-red-100" : soon ? "bg-amber-50 hover:bg-amber-100" : "hover:bg-gray-50"

interface MonthOption {
  key: string
  label: string
  asOf: string
  isCurrent: boolean
}

function buildMonthOptions(todayStr: string, pastMonths = 6): MonthOption[] {
  const cur = dayjs(todayStr)
  const opts: MonthOption[] = [
    {
      key: "current",
      label: `本月至今 (${cur.format("YYYY-MM")})`,
      asOf: todayStr,
      isCurrent: true,
    },
  ]
  for (let i = 1; i <= pastMonths; i++) {
    const m = cur.startOf("month").subtract(i, "month")
    opts.push({
      key: m.format("YYYY-MM"),
      label: `${m.format("YYYY-MM")}（整月）`,
      asOf: m.endOf("month").format("YYYY-MM-DD"),
      isCurrent: false,
    })
  }
  return opts
}

// 「按样品看」：同一样品的在手检项合成一行
interface SampleRow {
  sample_id: string
  project_id: string | null
  sample_name: string | null
  batch_number: string | null
  sample_received_dt: string | null
  tests: TesterTaskItem[]
  over_n: number
  soon_n: number
  inprogress_n: number
  unauthorized_n: number
  min_remaining: number
  is_over_target: boolean
  is_due_soon: boolean
}

function groupBySample(items: TesterTaskItem[]): SampleRow[] {
  const map = new Map<string, SampleRow>()
  for (const t of items) {
    const key = t.sample_id ?? "（无样品号）"
    let row = map.get(key)
    if (!row) {
      row = {
        sample_id: key,
        project_id: t.project_id,
        sample_name: t.sample_name,
        batch_number: t.batch_number,
        sample_received_dt: t.sample_received_dt,
        tests: [],
        over_n: 0,
        soon_n: 0,
        inprogress_n: 0,
        unauthorized_n: 0,
        min_remaining: Number.POSITIVE_INFINITY,
        is_over_target: false,
        is_due_soon: false,
      }
      map.set(key, row)
    }
    row.tests.push(t)
    if (t.is_over_target) row.over_n++
    if (t.is_due_soon) row.soon_n++
    if (t.bucket === "unauthorized") row.unauthorized_n++
    else row.inprogress_n++
    row.min_remaining = Math.min(row.min_remaining, t.remaining_biz_days)
  }
  const rows = [...map.values()]
  for (const r of rows) {
    r.is_over_target = r.over_n > 0
    r.is_due_soon = !r.is_over_target && r.soon_n > 0
  }
  return rows.sort(
    (a, b) =>
      (a.sample_received_dt ?? "").localeCompare(b.sample_received_dt ?? "") ||
      a.min_remaining - b.min_remaining
  )
}

export default function TesterPage() {
  const router = useRouter()
  const pathname = usePathname()
  const searchParams = useSearchParams()
  const groups = searchParams.getAll("groups")
  const urlTester = searchParams.get("tester")

  const today = dayjs().format("YYYY-MM-DD")
  const monthOptions = useMemo(() => buildMonthOptions(today, 6), [today])
  const [selectedMonthKey, setSelectedMonthKey] = useState("current")
  const activeMonth = monthOptions.find((m) => m.key === selectedMonthKey) ?? monthOptions[0]
  const asOf = activeMonth.asOf

  const [soonDays, setSoonDays] = useState(2)
  const [defaultTarget, setDefaultTarget] = useState(14)
  const [filter, setFilter] = useState<TaskFilter>("all")
  const [viewMode, setViewMode] = useState<ViewMode>("test")

  const [me, setMe] = useState<string | null>(null)
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 客户端挂载后读 localStorage 的标准写法
    setMe(getUser()?.username ?? null)
  }, [])

  const listQuery = useQuery({
    queryKey: ["tester-list", groups],
    queryFn: () => fetchTesterList({ groups: groups.length ? groups : undefined }),
    staleTime: 5 * 60 * 1000,
  })
  const testers = useMemo(() => listQuery.data ?? [], [listQuery.data])

  const selectedTester = useMemo(() => {
    if (urlTester) return urlTester
    if (!testers.length) return null
    if (me && testers.some((t) => t.employee_id === me)) return me
    return testers[0].employee_id
  }, [urlTester, testers, me])

  const selectTester = (id: string) => {
    const params = new URLSearchParams(searchParams.toString())
    params.set("tester", id)
    router.replace(`${pathname}?${params.toString()}`, { scroll: false })
    setFilter("all")
  }

  const q = selectedTester
    ? { tester: selectedTester, as_of: asOf, default_target: defaultTarget, soon_days: soonDays }
    : null

  const summaryQuery = useQuery({
    queryKey: ["tester-summary", q],
    queryFn: () => fetchTesterSummary(q!),
    enabled: !!q,
  })
  const tasksQuery = useQuery({
    queryKey: ["tester-tasks", q],
    queryFn: () => fetchTesterTasks(q!),
    enabled: !!q,
  })
  const monthlyQuery = useQuery({
    queryKey: ["tester-monthly", selectedTester, asOf],
    queryFn: () => fetchTesterMonthly({ tester: selectedTester!, months: 6, as_of: asOf }),
    enabled: !!selectedTester,
  })

  const summary = summaryQuery.data
  const allTasks = useMemo(() => tasksQuery.data?.items ?? [], [tasksQuery.data])

  const counts = useMemo(
    () => ({
      all: allTasks.length,
      inprogress: allTasks.filter((t) => t.bucket === "inprogress").length,
      over: allTasks.filter((t) => t.is_over_target).length,
      soon: allTasks.filter((t) => t.is_due_soon).length,
      unauthorized: allTasks.filter((t) => t.bucket === "unauthorized").length,
    }),
    [allTasks]
  )

  const filteredTasks = useMemo(
    () =>
      allTasks.filter((t) =>
        filter === "all"
          ? true
          : filter === "inprogress"
          ? t.bucket === "inprogress"
          : filter === "over"
          ? t.is_over_target
          : filter === "soon"
          ? t.is_due_soon
          : t.bucket === "unauthorized"
      ),
    [allTasks, filter]
  )
  const sampleRows = useMemo(() => groupBySample(filteredTasks), [filteredTasks])

  const selectedOption = testers.find((t) => t.employee_id === selectedTester)
  const displayName = selectedOption?.employee_name ?? summary?.employee_name ?? selectedTester ?? ""

  // 在手检项按方法（堆叠：已超 / 即将 / 正常）
  const methodChartOption = useMemo(() => {
    if (!allTasks.length) return null
    const agg = new Map<string, { over: number; soon: number; ok: number }>()
    for (const t of allTasks) {
      const k = t.method_name ?? t.method_code ?? "（未知）"
      const a = agg.get(k) ?? { over: 0, soon: 0, ok: 0 }
      if (t.is_over_target) a.over++
      else if (t.is_due_soon) a.soon++
      else a.ok++
      agg.set(k, a)
    }
    const rows = [...agg.entries()]
      .map(([name, v]) => ({ name, ...v, total: v.over + v.soon + v.ok }))
      .sort((a, b) => a.total - b.total)
    return {
      height: Math.max(220, rows.length * 26 + 60),
      option: {
        tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
        legend: { bottom: 0, textStyle: { fontSize: 10 } },
        grid: { left: 200, right: 40, top: 8, bottom: 52 },
        xAxis: { type: "value", minInterval: 1, axisLabel: { fontSize: 10 } },
        yAxis: {
          type: "category",
          data: rows.map((r) => r.name),
          axisLabel: { fontSize: 10, width: 190, overflow: "truncate" },
        },
        series: [
          { name: "已超时限", type: "bar", stack: "t", data: rows.map((r) => r.over), itemStyle: { color: "#ef4444" } },
          { name: "即将超时限", type: "bar", stack: "t", data: rows.map((r) => r.soon), itemStyle: { color: "#f59e0b" } },
          {
            name: "正常",
            type: "bar",
            stack: "t",
            data: rows.map((r) => r.ok),
            itemStyle: { color: "#3b82f6" },
            label: {
              show: true,
              position: "right",
              fontSize: 10,
              formatter: (p: { dataIndex: number }) => String(rows[p.dataIndex].total),
            },
          },
        ],
      },
    }
  }, [allTasks])

  // 近 6 个月检毕趋势：柱 = 检毕检项数，线 = 完成标准工时；tooltip 带日均工时、速度分位与 P90 周期
  const monthlyOption = useMemo(() => {
    const items = monthlyQuery.data?.items ?? []
    if (!items.length) return null
    return {
      tooltip: {
        trigger: "axis",
        formatter: (params: { name: string }[]) => {
          const it = items.find((d) => d.ym === params[0]?.name)
          if (!it) return ""
          const spd =
            it.speed_percentile_median != null
              ? `${(it.speed_percentile_median * 100).toFixed(0)}%${it.speed_is_small_sample ? "（小样本）" : ""}`
              : "—"
          return [
            `<b>${it.ym}</b>（${it.workdays} 工作日）`,
            `检毕检项：${it.completed_n}`,
            `标准工时：${it.std_hours.toFixed(1)} 小时`,
            `日均标准工时：${it.daily_std_hours != null ? it.daily_std_hours.toFixed(2) + " 小时" : "—"}`,
            `速度分位（越低越快）：${spd}`,
            `分配→检毕中位 / P90：${it.avg_cycle_days != null ? it.avg_cycle_days.toFixed(1) : "—"} / ${
              it.cycle_p90_days != null ? it.cycle_p90_days.toFixed(1) : "—"
            } 工作日`,
          ].join("<br/>")
        },
      },
      legend: { bottom: 0, textStyle: { fontSize: 10 } },
      grid: { left: 44, right: 48, top: 16, bottom: 36 },
      xAxis: { type: "category", data: items.map((d) => d.ym), axisLabel: { fontSize: 10 } },
      yAxis: [
        { type: "value", name: "检项", minInterval: 1, axisLabel: { fontSize: 10 } },
        { type: "value", name: "小时", axisLabel: { fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        {
          name: "检毕检项",
          type: "bar",
          data: items.map((d) => d.completed_n),
          itemStyle: { color: "#28B463", borderRadius: [3, 3, 0, 0] },
          label: { show: true, position: "top", fontSize: 10 },
        },
        {
          name: "标准工时",
          type: "line",
          yAxisIndex: 1,
          data: items.map((d) => d.std_hours),
          itemStyle: { color: "#1B6EC2" },
          lineStyle: { color: "#1B6EC2", width: 2 },
          symbol: "circle",
          symbolSize: 6,
        },
      ],
    }
  }, [monthlyQuery.data])

  const exportCsv = () => {
    if (viewMode === "test") {
      downloadCSV(
        filteredTasks.map((t) => ({
          样品编号: t.sample_id ?? "",
          项目编号: t.project_id ?? "",
          样品名称: t.sample_name ?? "",
          批号: t.batch_number ?? "",
          检验方法: t.method_name ?? "",
          "标准工时(min)": t.std_minutes ?? "",
          收样日期: fmtDate(t.sample_received_dt),
          分配日期: fmtDate(t.assigned_dt),
          "分配至今(工作日)": t.assigned_biz_days ?? "",
          "收样至今(工作日)": t.elapsed_biz_days,
          "时限(工作日)": t.target_days,
          "剩余(工作日)": t.remaining_biz_days,
          状态: t.bucket === "unauthorized" ? "检毕待授权" : "本人待检",
          是否超时限: t.is_over_target ? "是" : "",
        })),
        `tester_${selectedTester}_tasks_${asOf}.csv`
      )
    } else {
      downloadCSV(
        sampleRows.map((r) => ({
          样品编号: r.sample_id,
          项目编号: r.project_id ?? "",
          样品名称: r.sample_name ?? "",
          批号: r.batch_number ?? "",
          收样日期: fmtDate(r.sample_received_dt),
          剩余检项数: r.tests.length,
          本人待检: r.inprogress_n,
          检毕待授权: r.unauthorized_n,
          已超时限检项: r.over_n,
          "最紧剩余(工作日)": r.min_remaining,
          检验方法: r.tests.map((t) => t.method_name ?? t.method_code ?? "").join("；"),
        })),
        `tester_${selectedTester}_samples_${asOf}.csv`
      )
    }
  }

  // 速度主卡片配色：小样本/无数据一律标灰不作评价性告警
  const speedTheme = useMemo(() => {
    if (!summary || summary.speed_percentile_median == null || summary.speed_is_small_sample) {
      return { bg: "#F4F6F7", label: "#616A6B", value: "#7F8C8D" }
    }
    if (summary.speed_percentile_median < 0.5) {
      return { bg: "#E9F7EF", label: "#145A32", value: "#28B463" }
    }
    if (summary.speed_percentile_median <= 0.75) {
      return { bg: "#F5EEF8", label: "#6C3483", value: "#8E44AD" }
    }
    return { bg: "#FFF6E6", label: "#9A5B00", value: "#D67D00" }
  }, [summary])

  // 在手主卡片配色：仅当「本人待检」有超时限时亮红/橙，不把复核待授权积压算作本人拖延
  const pendingTheme = useMemo(() => {
    if (!summary) return { bg: "#EAF2F8", label: "#154360", value: "#2E86C1" }
    if (summary.inprogress_over_target_n > 0) return { bg: "#FDEDEC", label: "#922B21", value: "#C0392B" }
    if (summary.inprogress_due_soon_n > 0) return { bg: "#FFF6E6", label: "#9A5B00", value: "#D67D00" }
    return { bg: "#EAF2F8", label: "#154360", value: "#2E86C1" }
  }, [summary])

  const isLoading = listQuery.isLoading || (!!q && (summaryQuery.isLoading || tasksQuery.isLoading))
  const firstError = listQuery.error ?? summaryQuery.error ?? tasksQuery.error
  const isError = listQuery.isError || summaryQuery.isError || tasksQuery.isError
  const anyQueryError = isError || monthlyQuery.isError

  // 精简匿名首屏结果与异常观测（绝不上传检验员、检验组或样品信息）
  const mountTsRef = useRef<number>(0)
  const trackedInitialRef = useRef<boolean>(false)
  const trackedErrorRef = useRef<boolean>(false)
  useEffect(() => {
    mountTsRef.current = performance.now()
  }, [])
  useEffect(() => {
    if (trackedInitialRef.current) return
    if (listQuery.isSuccess && testers.length === 0 && !urlTester) {
      trackedInitialRef.current = true
      trackUiEvent({
        page: "tester",
        action: "page_view",
        outcome: "empty",
        load_ms: Math.round(performance.now() - mountTsRef.current),
      })
    } else if (summaryQuery.isSuccess && tasksQuery.isSuccess) {
      trackedInitialRef.current = true
      trackUiEvent({
        page: "tester",
        action: "page_view",
        outcome: allTasks.length > 0 || (summary?.month_completed_n ?? 0) > 0 ? "ok" : "empty",
        load_ms: Math.round(performance.now() - mountTsRef.current),
      })
    }
  }, [listQuery.isSuccess, testers.length, urlTester, summaryQuery.isSuccess, tasksQuery.isSuccess, allTasks.length, summary?.month_completed_n])
  useEffect(() => {
    if (anyQueryError && !trackedErrorRef.current) {
      trackedErrorRef.current = true
      trackUiEvent({ page: "tester", action: "load_error", outcome: "error" })
    } else if (!anyQueryError) {
      trackedErrorRef.current = false
    }
  }, [anyQueryError])

  return (
    <div className="space-y-6">
      {/* 标题 + 选人 + 月份 + 阈值 */}
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h1 className="text-xl font-semibold text-gray-900">
            检验员工作台{displayName && <span className="ml-2 text-indigo-600">· {displayName}</span>}
          </h1>
          <p className="text-xs text-gray-500 mt-1">
            基准日 {asOf} · 产出按检毕日归属，在手严格拆分「本人已分配待检」与「复核待授权」（排除取消/未到样/未分配）
            {groups.length > 0 && <span className="ml-2 text-blue-600">· 名单已按 {groups.join("、")} 过滤</span>}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex items-center gap-2 text-gray-600 whitespace-nowrap">
            检验员
            <select
              value={selectedTester ?? ""}
              onChange={(e) => selectTester(e.target.value)}
              className="min-w-[170px] border rounded px-2 py-1 text-sm text-gray-800 bg-white focus:outline-none focus:ring-1 focus:ring-blue-400"
            >
              {selectedTester && !selectedOption && (
                <option value={selectedTester}>{displayName}（不在当前名单）</option>
              )}
              {testers.map((t) => (
                <option key={t.employee_id} value={t.employee_id}>
                  {t.employee_name ?? t.employee_id}
                  {t.employee_id === me ? "（我）" : ""}
                  {t.pending_n > 0 ? ` · 在手 ${t.pending_n}` : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 text-gray-600 whitespace-nowrap">
            统计期
            <select
              value={selectedMonthKey}
              onChange={(e) => {
                setSelectedMonthKey(e.target.value)
                trackUiEvent({ page: "tester", action: "switch_period", outcome: "ok" })
              }}
              className="border rounded px-2 py-1 text-sm text-gray-800 bg-white focus:outline-none focus:ring-1 focus:ring-blue-400"
            >
              {monthOptions.map((m) => (
                <option key={m.key} value={m.key}>
                  {m.label}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-1.5 text-gray-600 whitespace-nowrap" title="剩余工作日 ≤ 此值即算「即将超时限」">
            即将超时限 ≤
            <input
              type="number"
              min={0}
              max={30}
              value={soonDays}
              onChange={(e) => setSoonDays(Math.max(0, parseInt(e.target.value) || 0))}
              className="w-14 border rounded px-2 py-1 text-sm text-gray-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
            />
            工作日
          </label>
          <label className="flex items-center gap-1.5 text-gray-600 whitespace-nowrap" title="方法未设全流程时限时按此值预警">
            默认时限
            <input
              type="number"
              min={1}
              max={365}
              value={defaultTarget}
              onChange={(e) => setDefaultTarget(Math.max(1, parseInt(e.target.value) || 1))}
              className="w-14 border rounded px-2 py-1 text-sm text-gray-700 focus:outline-none focus:ring-1 focus:ring-blue-400"
            />
            工作日
          </label>
        </div>
      </div>

      {isLoading && <p className="text-sm text-gray-400">加载中…</p>}
      {isError && <p className="text-sm text-red-500">{formatApiError(firstError)}</p>}
      {!listQuery.isLoading && testers.length === 0 && !urlTester && (
        <p className="text-sm text-gray-400">当前检验组下没有检验员记录，请在左侧切换检验组或选「全部检验组」。</p>
      )}

      {/* V1 指标区：4 张主卡片 + 2 项辅助指标 */}
      {summary && (
        <div className="space-y-3">
          {/* 4 张主卡片 */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {/* 主卡片 1：在手任务（本人待检 vs 待授权拆分） */}
            <div
              style={{ backgroundColor: pendingTheme.bg }}
              className="rounded-xl px-5 py-4 flex flex-col justify-between gap-2"
            >
              <div className="flex items-baseline justify-between">
                <p className="text-sm font-semibold" style={{ color: pendingTheme.label }}>
                  在手任务（{activeMonth.isCurrent ? "当前" : "期末"}）
                </p>
                <span className="text-xs font-medium tabular-nums" style={{ color: pendingTheme.label }}>
                  共 {summary.pending_std_hours.toFixed(1)} h
                </span>
              </div>
              <div className="flex items-baseline gap-2">
                <span className="text-4xl font-extrabold tabular-nums leading-none" style={{ color: pendingTheme.value }}>
                  {summary.inprogress_n.toLocaleString()}
                </span>
                <span className="text-xs font-semibold" style={{ color: pendingTheme.label }}>
                  项本人待检（{summary.inprogress_std_hours.toFixed(1)} h）
                </span>
              </div>
              <div className="text-xs space-y-0.5 border-t border-black/5 pt-2" style={{ color: pendingTheme.label }}>
                <div className="flex justify-between">
                  <span>本人待检超限 / 即将</span>
                  <span className="font-semibold tabular-nums">
                    {summary.inprogress_over_target_n} / {summary.inprogress_due_soon_n}
                  </span>
                </div>
                <div className="flex justify-between opacity-85">
                  <span>检毕待授权（复核环节）</span>
                  <span className="tabular-nums">
                    {summary.unauthorized_n} 项 · {summary.unauthorized_std_hours.toFixed(1)} h
                    {summary.unauthorized_over_target_n > 0 ? `（超 ${summary.unauthorized_over_target_n}）` : ""}
                  </span>
                </div>
              </div>
            </div>

            {/* 主卡片 2：本月完成标准工时（按检毕日） */}
            <div
              style={{ backgroundColor: "#EEF7FF" }}
              className="rounded-xl px-5 py-4 flex flex-col justify-between gap-2"
            >
              <div className="flex items-baseline justify-between">
                <p className="text-sm font-semibold text-[#0B5CAD]">
                  {activeMonth.isCurrent ? "本月完成标准工时" : "当月完成标准工时"}
                </p>
                <span className="text-xs font-medium text-[#0B5CAD]/80">按检毕日</span>
              </div>
              <div className="flex items-baseline gap-1.5">
                <span className="text-4xl font-extrabold tabular-nums leading-none text-[#1B6EC2]">
                  {summary.month_std_hours.toFixed(1)}
                </span>
                <span className="text-base font-semibold text-[#1B6EC2]">小时</span>
              </div>
              <div className="text-xs text-[#0B5CAD] space-y-1 border-t border-black/5 pt-2">
                <div className="flex justify-between">
                  <span>检毕 {summary.month_completed_n.toLocaleString()} 项</span>
                  <span className="opacity-80 tabular-nums">
                    上月 {summary.prev_month_std_hours.toFixed(1)} h（{summary.prev_month_completed_n} 项）
                  </span>
                </div>
                {summary.missing_std_alert ? (
                  <p
                    className="text-amber-800 bg-amber-100/90 rounded px-1.5 py-0.5 font-medium truncate"
                    title={summary.missing_std_methods.map((m) => `${m.method_name}(${m.method_code}): ${m.count}项`).join("；")}
                  >
                    ⚠ 缺失工时 {summary.missing_std_pct.toFixed(1)}%（{summary.missing_std_n} 项，如 {summary.missing_std_methods[0]?.method_code}）
                  </p>
                ) : (
                  <p className="opacity-75">
                    工时覆盖率 {(100 - summary.missing_std_pct).toFixed(1)}%
                    {summary.missing_std_n > 0 ? `（缺 ${summary.missing_std_n} 项）` : ""}
                  </p>
                )}
              </div>
            </div>

            {/* 主卡片 3：日均标准工时 */}
            <div
              style={{ backgroundColor: "#E9F7EF" }}
              className="rounded-xl px-5 py-4 flex flex-col justify-between gap-2"
            >
              <div className="flex items-baseline justify-between">
                <p className="text-sm font-semibold text-[#145A32]">日均标准工时</p>
                <span className="text-xs font-medium text-[#145A32]/80 tabular-nums">
                  {summary.elapsed_workdays} 工作日
                </span>
              </div>
              <div className="flex items-baseline gap-1.5">
                <span className="text-4xl font-extrabold tabular-nums leading-none text-[#28B463]">
                  {summary.month_daily_std_hours != null ? summary.month_daily_std_hours.toFixed(2) : "—"}
                </span>
                {summary.month_daily_std_hours != null && (
                  <span className="text-base font-semibold text-[#28B463]">小时/日</span>
                )}
              </div>
              <div className="text-xs text-[#145A32] space-y-0.5 border-t border-black/5 pt-2">
                <div className="flex justify-between">
                  <span>上月整月日均</span>
                  <span className="font-semibold tabular-nums">
                    {summary.prev_month_daily_std_hours != null
                      ? `${summary.prev_month_daily_std_hours.toFixed(2)} 小时/日`
                      : "—"}
                  </span>
                </div>
                <p className="opacity-75">按周一至周五理论工作日折算，月中整月可比</p>
              </div>
            </div>

            {/* 主卡片 4：个人检验速度分位（方案 B） */}
            <div
              style={{ backgroundColor: speedTheme.bg }}
              className="rounded-xl px-5 py-4 flex flex-col justify-between gap-2"
              title="方案 B：计算每条检项在同方法前 6 个月（不足 10 条回退前 12 个月，严排当月）历史耗时中的中位秩百分位，再按标准工时加权取下界阶梯中位数。数值越低越快，<50% 表示快于历史中位；仅作个人历史纵向趋势参考，不用于跨岗位排名。"
            >
              <div className="flex items-baseline justify-between">
                <p className="text-sm font-semibold" style={{ color: speedTheme.label }}>
                  个人检验速度分位
                </p>
                <span className="text-[11px] font-medium opacity-80" style={{ color: speedTheme.label }}>
                  越低越快 · 纵向比历史
                </span>
              </div>
              <div className="flex items-baseline gap-2">
                <span className="text-4xl font-extrabold tabular-nums leading-none" style={{ color: speedTheme.value }}>
                  {fmtPct(summary.speed_percentile_median)}
                </span>
                {summary.speed_percentile_median != null && summary.speed_percentile_median >= 0.995 && (
                  <span className="text-xs font-semibold text-amber-700">
                    中位 {summary.actual_cycle_median_days != null ? `${summary.actual_cycle_median_days.toFixed(1)} 天` : "—"}
                  </span>
                )}
              </div>
              <div className="text-xs space-y-0.5 border-t border-black/5 pt-2" style={{ color: speedTheme.label }}>
                {summary.speed_is_small_sample ? (
                  <p className="font-medium">
                    样本偏少（{summary.speed_valid_n} 项 / {summary.speed_valid_hours.toFixed(1)} h），标灰不告警
                  </p>
                ) : (
                  <div className="flex justify-between">
                    <span>
                      实际中位 {summary.actual_cycle_median_days != null ? `${summary.actual_cycle_median_days.toFixed(1)} 天` : "—"}
                    </span>
                    <span className="opacity-85 tabular-nums">
                      上月 {fmtPct(summary.prev_speed_percentile_median)}
                    </span>
                  </div>
                )}
                <p className="opacity-75 truncate">
                  {summary.speed_low_hist_n > 0
                    ? `含 ${summary.speed_low_hist_n} 项历史不足(<10)低可信`
                    : summary.speed_fallback_12m_n > 0
                    ? `有效 ${summary.speed_valid_n} 项（${summary.speed_fallback_12m_n} 项回退12月基准）`
                    : `有效 ${summary.speed_valid_n} 项 · 仅个人历史趋势，不跨岗排名`}
                </p>
              </div>
            </div>
          </div>

          {/* 2 项辅助指标条 */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            {/* 辅助指标 1：检验周期 P90 及慢件数 */}
            <div className="rounded-lg border border-gray-200 bg-white px-4 py-3 flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-xs font-semibold text-gray-700">
                  检验周期 P90 及慢件数
                  <span className="ml-1.5 font-normal text-gray-400">（分配 → 检毕实际工作日，辅助）</span>
                </p>
                <p className="text-[11px] text-gray-400 mt-0.5">
                  中位 {summary.actual_cycle_median_days != null ? `${summary.actual_cycle_median_days.toFixed(1)} 工作日` : "—"} ·
                  慢件 = 耗时严格高于同方法历史 P90 的检项
                </p>
              </div>
              <div className="flex items-center gap-5 tabular-nums">
                <div className="text-right">
                  <div className="text-[11px] text-gray-400">实际周期 P90</div>
                  <div className="text-lg font-bold text-gray-800">
                    {summary.cycle_p90_days != null ? `${summary.cycle_p90_days.toFixed(1)} 天` : "样本不足"}
                  </div>
                </div>
                <div className="text-right">
                  <div className="text-[11px] text-gray-400">慢件数</div>
                  <div className={`text-lg font-bold ${summary.slow_test_n > 0 ? "text-amber-600" : "text-gray-700"}`}>
                    {summary.slow_test_n} 项
                  </div>
                </div>
              </div>
            </div>

            {/* 辅助指标 2：任务消化率 */}
            <div className="rounded-lg border border-gray-200 bg-white px-4 py-3 flex flex-wrap items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="text-xs font-semibold text-gray-700">
                    任务消化率
                    <span className="ml-1.5 font-normal text-gray-400">（流转辅助，守恒口径）</span>
                  </p>
                  {summary.last3_spike_alert && (
                    <span className="px-1.5 py-0.5 text-[11px] rounded bg-amber-100 text-amber-800 font-medium">
                      ⚠ 末3工作日新分占 {summary.last3_assigned_pct.toFixed(1)}%
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-gray-400 mt-0.5">
                  期初待检 {summary.digestion_open_hours.toFixed(1)}h + 本期新分 {summary.digestion_new_hours.toFixed(1)}h →
                  池内检毕 {summary.digestion_done_hours.toFixed(1)}h
                  {summary.digestion_outside_hours > 0 ? `（池外 ${summary.digestion_outside_hours.toFixed(1)}h）` : ""}
                  {!summary.last3_spike_alert ? ` · 末3日新分占 ${summary.last3_assigned_pct.toFixed(1)}%` : ""}
                </p>
              </div>
              <div className="text-right tabular-nums">
                <div className="text-[11px] text-gray-400">池内消化率</div>
                <div className="text-lg font-bold text-indigo-700">
                  {summary.digestion_rate != null ? `${summary.digestion_rate.toFixed(1)}%` : "—"}
                </div>
              </div>
            </div>
          </div>

          {/* 缺失工时单列明细条（当有缺失时显式告知业务人员补录） */}
          {summary.missing_std_n > 0 && (
            <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3.5 py-2 text-xs text-amber-900 flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="font-semibold">工时缺失方法（不参与工时加权速度计算）：</span>
              {summary.missing_std_methods.map((m) => (
                <span key={m.method_code} className="px-1.5 py-0.5 rounded bg-white border border-amber-200 text-amber-800">
                  {m.method_name}（{m.method_code}）× {m.count}
                </span>
              ))}
            </div>
          )}

          <p className="text-xs text-gray-400">
            口径说明：本期 = {dayjs(asOf).startOf("month").format("YYYY-MM-DD")} ~ {asOf}，产出按检毕日归属；
            在手超时限 = 收样至今工作日 &gt; 全流程参考时限（未设按 {defaultTarget} 天），最老在手收样于{" "}
            {summary.oldest_received_dt ? fmtDate(summary.oldest_received_dt) : "—"}；
            注：历史转单无法在当前快照完全还原，源库物理删项已由 ETL 源端对账自动隔离。
          </p>
        </div>
      )}

      {/* 在手任务清单 */}
      {tasksQuery.data && (
        <Card>
          <CardHeader className="pb-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-sm font-medium text-gray-700">
                在手任务清单
                <span className="ml-2 text-xs font-normal text-gray-400">
                  {viewMode === "test" ? `${filteredTasks.length} 项检项` : `${sampleRows.length} 个样品 / ${filteredTasks.length} 项检项`}
                  {filter !== "all" && <span className="text-gray-300"> / 全部 {allTasks.length}</span>}
                </span>
              </CardTitle>
              <div className="flex flex-wrap items-center gap-3">
                <div className="flex rounded border text-xs overflow-hidden">
                  {FILTERS.map((f, idx) => (
                    <button
                      key={f.key}
                      onClick={() => {
                        setFilter(f.key)
                        trackUiEvent({ page: "tester", action: `filter_${f.key}`, outcome: "ok" })
                      }}
                      className={`px-2.5 py-1 transition-colors ${idx > 0 ? "border-l" : ""} ${
                        filter === f.key ? "bg-indigo-600 text-white" : "text-gray-500 hover:bg-gray-50"
                      }`}
                    >
                      {f.label}
                      <span className={`ml-1 tabular-nums ${filter === f.key ? "text-indigo-200" : "text-gray-400"}`}>
                        {counts[f.key]}
                      </span>
                    </button>
                  ))}
                </div>
                <div className="flex rounded border text-xs overflow-hidden">
                  {(["test", "sample"] as ViewMode[]).map((m, idx) => (
                    <button
                      key={m}
                      onClick={() => {
                        setViewMode(m)
                        trackUiEvent({ page: "tester", action: m === "test" ? "view_test" : "view_sample", outcome: "ok" })
                      }}
                      className={`px-2.5 py-1 transition-colors ${idx > 0 ? "border-l" : ""} ${
                        viewMode === m ? "bg-gray-700 text-white" : "text-gray-500 hover:bg-gray-50"
                      }`}
                    >
                      {m === "test" ? "按检项" : "按样品"}
                    </button>
                  ))}
                </div>
                <button
                  onClick={() => {
                    try {
                      exportCsv()
                      trackUiEvent({ page: "tester", action: "export_csv", outcome: "ok" })
                    } catch {
                      trackUiEvent({ page: "tester", action: "export_csv", outcome: "error" })
                    }
                  }}
                  disabled={filteredTasks.length === 0}
                  className="text-xs text-indigo-600 hover:text-indigo-800 border border-indigo-200 rounded px-2 py-0.5 transition-colors disabled:opacity-40"
                >
                  导出 CSV
                </button>
              </div>
            </div>
            <p className="text-xs text-gray-400 mt-1">
              最老收样的在前 · <span className="inline-block w-3 h-3 align-middle rounded-sm bg-red-100 border border-red-200" /> 已超时限
              <span className="ml-2 inline-block w-3 h-3 align-middle rounded-sm bg-amber-100 border border-amber-200" /> 即将超时限
              · 时限后带 * 表示该方法未设全流程时限，按默认 {defaultTarget} 天
            </p>
          </CardHeader>
          <CardContent className="px-0 pb-4">
            <div className="overflow-x-auto max-h-[640px] overflow-y-auto">
              {viewMode === "test" ? (
                <table className="w-full text-xs">
                  <thead className="sticky top-0 z-10 bg-gray-50">
                    <tr className="border-b bg-gray-50 text-gray-500">
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">样品编号</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">项目</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">样品名称</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">批号</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">检验方法</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">收样日</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">分配日</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap" title="分配日至基准日的工作日（个人可控耗时）">
                        分配至今
                      </th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap" title="收样日至基准日的工作日（全流程已耗时）">
                        收样至今
                      </th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">时限</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">剩余</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">状态</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-100">
                    {filteredTasks.length === 0 ? (
                      <tr>
                        <td colSpan={12} className="px-4 py-8 text-center text-gray-400">
                          {allTasks.length === 0 ? "当前没有在手检项 🎉" : "无匹配数据"}
                        </td>
                      </tr>
                    ) : (
                      filteredTasks.map((t) => (
                        <tr key={t.test_id} className={`transition-colors ${rowClass(t.is_over_target, t.is_due_soon)}`}>
                          <td className="px-3 py-2 font-mono text-gray-800 whitespace-nowrap">{t.sample_id ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{t.project_id ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-700 max-w-[160px] truncate" title={t.sample_name ?? ""}>{t.sample_name ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{t.batch_number ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-700 max-w-[200px] truncate" title={t.method_name ?? ""}>{t.method_name ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{fmtDate(t.sample_received_dt)}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{fmtDate(t.assigned_dt)}</td>
                          <td className="px-3 py-2 text-right tabular-nums text-gray-700 whitespace-nowrap">
                            {t.assigned_biz_days != null ? `${t.assigned_biz_days} 天` : "—"}
                          </td>
                          <td className="px-3 py-2 text-right tabular-nums text-gray-500 whitespace-nowrap">{t.elapsed_biz_days} 天</td>
                          <td className="px-3 py-2 text-right tabular-nums text-gray-500 whitespace-nowrap" title={t.target_is_default ? "方法未设时限，按默认" : undefined}>
                            {t.target_days}{t.target_is_default ? "*" : ""}
                          </td>
                          <td className="px-3 py-2 text-right tabular-nums whitespace-nowrap">{remainingCell(t)}</td>
                          <td className="px-3 py-2">{bucketBadge(t.bucket)}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              ) : (
                <table className="w-full text-xs">
                  <thead className="sticky top-0 z-10 bg-gray-50">
                    <tr className="border-b bg-gray-50 text-gray-500">
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">样品编号</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">项目</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">样品名称</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">批号</th>
                      <th className="px-3 py-2 text-left font-medium whitespace-nowrap">收样日</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">剩余检项</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">本人待检</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">待授权</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">已超</th>
                      <th className="px-3 py-2 text-right font-medium whitespace-nowrap">最紧剩余</th>
                      <th className="px-3 py-2 text-left font-medium">待做方法</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-100">
                    {sampleRows.length === 0 ? (
                      <tr>
                        <td colSpan={11} className="px-4 py-8 text-center text-gray-400">
                          {allTasks.length === 0 ? "当前没有在手检项 🎉" : "无匹配数据"}
                        </td>
                      </tr>
                    ) : (
                      sampleRows.map((r) => (
                        <tr key={r.sample_id} className={`transition-colors ${rowClass(r.is_over_target, r.is_due_soon)}`}>
                          <td className="px-3 py-2 font-mono text-gray-800 whitespace-nowrap">{r.sample_id}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{r.project_id ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-700 max-w-[160px] truncate" title={r.sample_name ?? ""}>{r.sample_name ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{r.batch_number ?? "—"}</td>
                          <td className="px-3 py-2 text-gray-600 whitespace-nowrap">{fmtDate(r.sample_received_dt)}</td>
                          <td className="px-3 py-2 text-right tabular-nums font-medium text-gray-800">{r.tests.length}</td>
                          <td className={`px-3 py-2 text-right tabular-nums ${r.inprogress_n > 0 ? "text-amber-700 font-medium" : "text-gray-400"}`}>{r.inprogress_n}</td>
                          <td className={`px-3 py-2 text-right tabular-nums ${r.unauthorized_n > 0 ? "text-blue-700" : "text-gray-400"}`}>{r.unauthorized_n}</td>
                          <td className={`px-3 py-2 text-right tabular-nums ${r.over_n > 0 ? "text-red-600 font-semibold" : "text-gray-400"}`}>{r.over_n}</td>
                          <td className="px-3 py-2 text-right tabular-nums whitespace-nowrap">
                            {remainingCell({ remaining_biz_days: r.min_remaining, is_over_target: r.is_over_target, is_due_soon: r.is_due_soon })}
                          </td>
                          <td className="px-3 py-2 text-gray-600">
                            <div className="flex flex-wrap gap-1">
                              {r.tests.map((t) => (
                                <span
                                  key={t.test_id}
                                  title={`${t.method_name ?? ""} · 剩余 ${t.remaining_biz_days} 工作日`}
                                  className={`px-1.5 py-0.5 rounded border text-[11px] whitespace-nowrap ${
                                    t.is_over_target
                                      ? "bg-red-100 border-red-200 text-red-700"
                                      : t.is_due_soon
                                      ? "bg-amber-100 border-amber-200 text-amber-700"
                                      : t.bucket === "unauthorized"
                                      ? "bg-blue-50 border-blue-200 text-blue-700"
                                      : "bg-white border-gray-200 text-gray-600"
                                  }`}
                                >
                                  {t.method_name ?? t.method_code ?? "—"}
                                </span>
                              ))}
                            </div>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {/* 辅助图表：在手按方法 + 近 6 月检毕趋势 */}
      {selectedTester && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader className="pb-1">
              <CardTitle className="text-sm font-medium text-gray-700">在手检项按方法汇总</CardTitle>
              <p className="text-xs text-gray-400">同一方法可集中安排上机；数字为该方法在手总数</p>
            </CardHeader>
            <CardContent>
              {methodChartOption ? (
                <ReactECharts option={methodChartOption.option} notMerge={true} style={{ height: methodChartOption.height }} />
              ) : (
                <p className="text-sm text-gray-400 py-8 text-center">当前没有在手检项</p>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-1">
              <CardTitle className="text-sm font-medium text-gray-700">近 6 个月检毕趋势</CardTitle>
              <p className="text-xs text-gray-400">按检毕日归属；柱 = 检毕检项数，线 = 完成标准工时（小时）；悬停看日均工时、速度分位与 P90</p>
            </CardHeader>
            <CardContent>
              {monthlyOption ? (
                <ReactECharts option={monthlyOption} notMerge={true} style={{ height: 300 }} />
              ) : (
                <p className="text-sm text-gray-400 py-8 text-center">{monthlyQuery.isLoading ? "加载中…" : "暂无数据"}</p>
              )}
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  )
}
