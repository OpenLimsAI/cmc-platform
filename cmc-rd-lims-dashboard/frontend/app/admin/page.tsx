"use client"

import { useEffect, useMemo, useRef, useState } from "react"
import api, { fetchGroups, formatApiError, logout } from "@/lib/api"
import { getToken, getUser, isAdmin, withBase, type AuthUser } from "@/lib/auth"
import { Button } from "@/components/ui/button"
import { Pencil, Check, X, Upload, Plus, Sparkles, ChevronDown, ChevronUp } from "lucide-react"

// ---------- types ----------
interface MethodItem { method_code: string; method_name: string | null; std_minutes: number | null; target_days: number | null }
interface DiscoveredMethodItem { method_code: string; method_name: string; tests_n: number; groups: string[]; last_received_dt: string | null; was_deleted?: boolean }
interface EmployeeItem { employee_id: string; employee_name: string | null; department: string | null }

// --- inline-editable cell ---
function EditableCell({
  value,
  type = "text",
  onSave,
}: {
  value: string | number | null
  type?: "text" | "number"
  onSave: (v: string) => Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState(String(value ?? ""))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const save = async () => {
    setSaving(true)
    setError(null)
    try {
      await onSave(val)
      setEditing(false)
    } catch (e) {
      const msg = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setError(msg ?? "保存失败")
    } finally {
      setSaving(false)
    }
  }

  if (editing) {
    return (
      <div>
        <div className="flex items-center gap-1">
          <input
            autoFocus
            type={type}
            value={val}
            onChange={(e) => setVal(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") save(); if (e.key === "Escape") setEditing(false) }}
            className="border rounded px-1 py-0.5 text-sm w-full focus:outline-none focus:ring-1 focus:ring-indigo-400"
          />
          <button onClick={save} disabled={saving} className="text-green-600 hover:text-green-700"><Check size={14} /></button>
          <button onClick={() => { setEditing(false); setError(null) }} className="text-gray-400 hover:text-gray-600"><X size={14} /></button>
        </div>
        {error && <p className="text-xs text-red-500 mt-0.5">{error}</p>}
      </div>
    )
  }

  return (
    <div className="flex items-center gap-1 group">
      <span className="text-sm">{value ?? <span className="text-gray-300">—</span>}</span>
      <button
        onClick={() => { setVal(String(value ?? "")); setEditing(true) }}
        className="opacity-0 group-hover:opacity-100 text-gray-400 hover:text-indigo-500 transition-opacity"
      >
        <Pencil size={12} />
      </button>
    </div>
  )
}

// --- upload button ---
function UploadButton({ url, onDone }: { url: string; onDone: () => void }) {
  const ref = useRef<HTMLInputElement>(null)
  const [status, setStatus] = useState<string | null>(null)

  const handleFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    setStatus("上传中…")
    const form = new FormData()
    form.append("file", file)
    try {
      const { data } = await api.post<{ upserted: number }>(url, form, {
        headers: { "Content-Type": "multipart/form-data" },
      })
      setStatus(`已更新 ${data.upserted} 条`)
      onDone()
    } catch (err) {
      setStatus(formatApiError(err, "上传失败"))
    }
    e.target.value = ""
  }

  return (
    <div className="flex items-center gap-2">
      <input ref={ref} type="file" accept=".xlsx" className="hidden" onChange={handleFile} />
      <Button variant="outline" size="sm" onClick={() => ref.current?.click()}>
        <Upload size={14} className="mr-1" /> 导入 Excel (.xlsx)
      </Button>
      {status && (
        <span className={`text-xs ${status.startsWith("已更新") || status === "上传中…" ? "text-gray-500" : "text-red-500"}`}>
          {status}
        </span>
      )}
    </div>
  )
}

// --- methods tab ---
function MethodsTab() {
  const [rows, setRows] = useState<MethodItem[]>([])
  const [search, setSearch] = useState("")
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const [newRow, setNewRow] = useState({ method_code: "", method_name: "", std_minutes: "", target_days: "" })
  const [saveError, setSaveError] = useState("")
  const [loadError, setLoadError] = useState<string | null>(null)

  // LIMS 未入库方法按需发现 + 勾选一键加入
  const [discoverOpen, setDiscoverOpen] = useState(false)
  const [discoverDays, setDiscoverDays] = useState<number>(90)
  const [discoverGroup, setDiscoverGroup] = useState<string>("TT7")
  const [groupOptions, setGroupOptions] = useState<string[]>([])
  const [discovered, setDiscovered] = useState<DiscoveredMethodItem[]>([])
  const [discoverLoading, setDiscoverLoading] = useState(true)
  const [discoverError, setDiscoverError] = useState<string | null>(null)
  const [selectedCodes, setSelectedCodes] = useState<Set<string>>(new Set())
  const [importing, setImporting] = useState(false)
  const [importNotice, setImportNotice] = useState<string | null>(null)

  const load = async () => {
    setLoading(true)
    setLoadError(null)
    try {
      const { data } = await api.get<MethodItem[]>("/api/v1/admin/methods")
      setRows(data)
    } catch (e) {
      const msg = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setLoadError(msg ?? "加载失败，请检查网络或数据库权限后重试")
    } finally {
      setLoading(false)
    }
  }

  // eslint-disable-next-line react-hooks/set-state-in-effect -- 挂载时拉取数据的标准写法，loading 初值已是 true
  useEffect(() => { load() }, [])
  useEffect(() => {
    fetchGroups().then((list) => setGroupOptions(list)).catch(() => {})
  }, [])
  useEffect(() => {
    let cancelled = false
    const params: { days: number; groups?: string[] } = { days: discoverDays }
    if (discoverGroup) params.groups = [discoverGroup]
    api
      .get<DiscoveredMethodItem[]>("/api/v1/admin/methods/discover", { params })
      .then(({ data }) => {
        if (cancelled) return
        setDiscovered(data)
        setSelectedCodes(new Set())
        setDiscoverError(null)
        setDiscoverLoading(false)
      })
      .catch((e) => {
        if (cancelled) return
        setDiscoverError(formatApiError(e, "获取未入库方法失败"))
        setDiscoverLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [discoverDays, discoverGroup])

  const toggleSelect = (code: string) => {
    setSelectedCodes((prev) => {
      const next = new Set(prev)
      if (next.has(code)) next.delete(code)
      else next.add(code)
      return next
    })
  }

  const toggleSelectAll = () => {
    if (selectedCodes.size === discovered.length) {
      setSelectedCodes(new Set())
    } else {
      setSelectedCodes(new Set(discovered.map((d) => d.method_code)))
    }
  }

  const batchImportSelected = async () => {
    const picked = discovered.filter((d) => selectedCodes.has(d.method_code))
    if (!picked.length) return
    setImporting(true)
    setImportNotice(null)
    try {
      const { data } = await api.post<{ imported: number; skipped: number; items: MethodItem[] }>(
        "/api/v1/admin/methods/batch-import",
        {
          items: picked.map((p) => ({
            method_code: p.method_code,
            method_name: p.method_name || p.method_code,
          })),
        }
      )
      setRows((prev) => {
        const existing = new Set(prev.map((r) => r.method_code))
        const added = data.items.filter((i) => !existing.has(i.method_code))
        return [...added, ...prev]
      })
      const importedSet = new Set(picked.map((p) => p.method_code))
      setDiscovered((prev) => prev.filter((d) => !importedSet.has(d.method_code)))
      setSelectedCodes(new Set())
      setImportNotice(`已成功加入 ${data.imported} 个方法（新加入项已置顶在下方表格，可直接点击填写标准工时）`)
    } catch (e) {
      setImportNotice(formatApiError(e, "批量加入失败"))
    } finally {
      setImporting(false)
    }
  }

  const prefillNewFromDiscovered = (item: DiscoveredMethodItem) => {
    setAdding(true)
    setSaveError("")
    setNewRow({
      method_code: item.method_code,
      method_name: item.method_name || item.method_code,
      std_minutes: "",
      target_days: "",
    })
  }

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return rows
    return rows.filter(
      (r) =>
        r.method_code.toLowerCase().includes(q) ||
        (r.method_name ?? "").toLowerCase().includes(q)
    )
  }, [rows, search])

  const parseStrictPositiveInt = (raw: string): number | null => {
    const t = raw.trim()
    if (!t) return null
    if (!/^[1-9]\d*$/.test(t)) {
      throw new Error("检验期限必须为正整数（如 3、14，不支持小数）")
    }
    return Number(t)
  }

  const updateField = async (code: string, field: "method_name" | "std_minutes" | "target_days", val: string) => {
    const trimmed = val.trim()
    let payload: Record<string, string | number | null>
    if (field === "std_minutes") {
      if (trimmed && (!/^\d+(\.\d+)?$/.test(trimmed) || Number(trimmed) < 0)) {
        throw { response: { data: { detail: "标准工时必须为非负数字" } } }
      }
      payload = { std_minutes: trimmed ? Number(trimmed) : null }
    } else if (field === "target_days") {
      try {
        payload = { target_days: parseStrictPositiveInt(trimmed) }
      } catch (e) {
        throw { response: { data: { detail: (e as Error).message } } }
      }
    } else {
      payload = { method_name: trimmed }
    }
    const { data } = await api.put<MethodItem>(`/api/v1/admin/methods/${encodeURIComponent(code)}`, payload)
    setRows((prev) => prev.map((r) => (r.method_code === code ? data : r)))
  }

  const saveNew = async () => {
    if (!newRow.method_code.trim()) { setSaveError("方法编码不能为空"); return }
    let parsedTarget: number | null = null
    try {
      parsedTarget = parseStrictPositiveInt(newRow.target_days)
    } catch (e) {
      setSaveError((e as Error).message)
      return
    }
    setSaveError("")
    try {
      const { data } = await api.post<MethodItem>("/api/v1/admin/methods", {
        method_code: newRow.method_code.trim(),
        method_name: newRow.method_name.trim() || null,
        std_minutes: newRow.std_minutes.trim() ? Number(newRow.std_minutes.trim()) : null,
        target_days: parsedTarget,
      })
      setRows((prev) => [data, ...prev])
      setDiscovered((prev) => prev.filter((d) => d.method_code !== data.method_code))
      setAdding(false)
      setNewRow({ method_code: "", method_name: "", std_minutes: "", target_days: "" })
    } catch (e: unknown) {
      const msg = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setSaveError(msg ?? "保存失败")
    }
  }

  return (
    <div className="space-y-3">
      {/* 发现 LIMS 未入库方法：按检验组与时间窗按需筛选，支持勾选批量加入或单条填入新增 */}
      <div className="rounded-lg border border-amber-200 bg-amber-50/50 px-3.5 py-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            onClick={() => setDiscoverOpen((o) => !o)}
            className="flex items-center gap-2 text-xs font-medium text-amber-900 hover:text-amber-700"
          >
            <Sparkles size={14} className="text-amber-600" />
            <span>
              发现 LIMS 未入库方法：
              {discoverLoading
                ? "检查中…"
                : `${discoverGroup || "全部检验组"} · 近 ${discoverDays === 730 ? "2 年(2025至今)" : `${discoverDays} 天`} 共 ${discovered.length} 个`}
            </span>
            {discoverOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
          </button>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <select
              value={discoverGroup}
              onChange={(e) => {
                setSelectedCodes(new Set())
                setDiscoverLoading(true)
                setDiscoverGroup(e.target.value)
              }}
              className="border border-amber-200 rounded bg-white px-2 py-0.5 text-xs text-gray-700"
              aria-label="筛选未入库方法的检验组"
            >
              <option value="">全部检验组</option>
              {!groupOptions.includes("TT7") && <option value="TT7">TT7</option>}
              {groupOptions.map((g) => (
                <option key={g} value={g}>{g}</option>
              ))}
            </select>
            <select
              value={discoverDays}
              onChange={(e) => {
                setSelectedCodes(new Set())
                setDiscoverLoading(true)
                setDiscoverDays(Number(e.target.value))
              }}
              className="border border-amber-200 rounded bg-white px-2 py-0.5 text-xs text-gray-700"
              aria-label="筛选未入库方法的时间范围"
            >
              <option value={90}>近 90 天</option>
              <option value={365}>近 1 年</option>
              <option value={730}>2025 至今</option>
            </select>
            {!discoverOpen && discovered.length > 0 && (
              <Button size="sm" variant="outline" className="h-6 px-2 text-xs bg-white" onClick={() => setDiscoverOpen(true)}>
                查看并选择加入
              </Button>
            )}
          </div>
        </div>

        {importNotice && (
          <p className="mt-2 text-xs text-emerald-700 bg-emerald-50 border border-emerald-200 rounded px-2.5 py-1">
            {importNotice}
          </p>
        )}

        {discoverOpen && (
          <div className="mt-3 space-y-2">
            {discoverError ? (
              <p className="text-xs text-red-500">{discoverError}</p>
            ) : discovered.length === 0 ? (
              <p className="text-xs text-gray-500 py-2">当前筛选条件下没有未入库的 LIMS 检验方法。</p>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-amber-800">
                    按使用次数降序排列；勾选需要的项目点击「一键加入所选」，或点单行「填入新增」顺手填工时。
                  </span>
                  <Button
                    size="sm"
                    disabled={selectedCodes.size === 0 || importing || discoverLoading}
                    onClick={batchImportSelected}
                    className="h-7 px-3 text-xs"
                  >
                    {importing ? "加入中…" : `一键加入所选 (${selectedCodes.size})`}
                  </Button>
                </div>
                <div className="max-h-64 overflow-auto rounded border border-amber-200 bg-white">
                  <table className="w-full text-xs">
                    <thead className="bg-amber-50/70 text-gray-600 sticky top-0">
                      <tr>
                        <th className="px-2.5 py-1.5 w-8 text-center">
                          <input
                            type="checkbox"
                            checked={discovered.length > 0 && selectedCodes.size === discovered.length}
                            onChange={toggleSelectAll}
                            aria-label="全选未入库方法"
                          />
                        </th>
                        <th className="px-2.5 py-1.5 text-left w-32">方法编码</th>
                        <th className="px-2.5 py-1.5 text-left">LIMS 方法名称</th>
                        <th className="px-2.5 py-1.5 text-right w-20">检项数</th>
                        <th className="px-2.5 py-1.5 text-left w-24">检验组</th>
                        <th className="px-2.5 py-1.5 text-left w-24">最近收样</th>
                        <th className="px-2.5 py-1.5 text-right w-24">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {discovered.map((d) => (
                        <tr key={d.method_code} className="hover:bg-amber-50/40">
                          <td className="px-2.5 py-1.5 text-center">
                            <input
                              type="checkbox"
                              checked={selectedCodes.has(d.method_code)}
                              onChange={() => toggleSelect(d.method_code)}
                            />
                          </td>
                          <td className="px-2.5 py-1.5 font-mono text-gray-800">{d.method_code}</td>
                          <td className="px-2.5 py-1.5 text-gray-700">
                            {d.method_name || <span className="text-gray-300">（LIMS 名称为空）</span>}
                            {d.was_deleted && (
                              <span className="ml-1.5 px-1 py-0.5 text-[10px] rounded bg-amber-100 text-amber-800" title="该方法曾被软删除，加入后将恢复原记录">
                                曾软删除
                              </span>
                            )}
                          </td>
                          <td className="px-2.5 py-1.5 text-right tabular-nums font-medium text-amber-800">{d.tests_n}</td>
                          <td className="px-2.5 py-1.5 text-gray-500">{d.groups.join(", ") || "—"}</td>
                          <td className="px-2.5 py-1.5 text-gray-500 tabular-nums">{d.last_received_dt ?? "—"}</td>
                          <td className="px-2.5 py-1.5 text-right">
                            <button
                              type="button"
                              onClick={() => prefillNewFromDiscovered(d)}
                              className="text-indigo-600 hover:text-indigo-800 font-medium"
                            >
                              填入新增
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        )}
      </div>

      <div className="flex flex-wrap justify-between items-center gap-2">
        <div className="flex items-center gap-3">
          <p className="text-sm text-gray-500">
            共 {rows.length} 条方法{search.trim() ? `（匹配 ${filteredRows.length} 条）` : ""}
          </p>
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索方法编码 / 名称"
            className="border rounded px-2.5 py-1 text-xs text-gray-700 w-52 focus:outline-none focus:ring-1 focus:ring-indigo-400"
          />
        </div>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => { setAdding(true); setSaveError("") }}>
            <Plus size={14} className="mr-1" /> 新增
          </Button>
          <UploadButton url="/api/v1/admin/methods/upload" onDone={load} />
        </div>
      </div>
      {loading ? (
        <p className="text-sm text-gray-400">加载中…</p>
      ) : loadError ? (
        <div className="text-sm text-red-500 flex items-center gap-3">
          <span>{loadError}</span>
          <Button size="sm" variant="outline" onClick={load}>重试</Button>
        </div>
      ) : (
        <div className="overflow-auto rounded-lg border">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-xs text-gray-500 uppercase">
              <tr>
                <th className="px-3 py-2 text-left w-36">方法编码</th>
                <th className="px-3 py-2 text-left">方法名称</th>
                <th className="px-3 py-2 text-right w-32">标准工时 (min)</th>
                <th className="px-3 py-2 text-right w-28">检验期限 (天)</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {adding && (
                <tr className="bg-indigo-50">
                  <td className="px-3 py-1.5">
                    <input
                      autoFocus
                      placeholder="方法编码 *"
                      value={newRow.method_code}
                      onChange={(e) => setNewRow((p) => ({ ...p, method_code: e.target.value }))}
                      className="border rounded px-1 py-0.5 text-sm w-full focus:outline-none focus:ring-1 focus:ring-indigo-400"
                    />
                  </td>
                  <td className="px-3 py-1.5">
                    <input
                      placeholder="方法名称"
                      value={newRow.method_name}
                      onChange={(e) => setNewRow((p) => ({ ...p, method_name: e.target.value }))}
                      className="border rounded px-1 py-0.5 text-sm w-full focus:outline-none focus:ring-1 focus:ring-indigo-400"
                    />
                  </td>
                  <td className="px-3 py-1.5 text-right">
                    <input
                      type="number"
                      step="0.1"
                      placeholder="分钟"
                      value={newRow.std_minutes}
                      onChange={(e) => setNewRow((p) => ({ ...p, std_minutes: e.target.value }))}
                      className="border rounded px-1 py-0.5 text-sm w-20 text-right focus:outline-none focus:ring-1 focus:ring-indigo-400"
                    />
                  </td>
                  <td className="px-3 py-1.5">
                    <div className="flex items-center gap-1 justify-end">
                      <input
                        type="number"
                        placeholder="天"
                        value={newRow.target_days}
                        onChange={(e) => setNewRow((p) => ({ ...p, target_days: e.target.value }))}
                        className="border rounded px-1 py-0.5 text-sm w-16 text-right focus:outline-none focus:ring-1 focus:ring-indigo-400"
                      />
                      <button onClick={saveNew} className="text-green-600 hover:text-green-700"><Check size={14} /></button>
                      <button onClick={() => { setAdding(false); setSaveError("") }} className="text-gray-400 hover:text-gray-600"><X size={14} /></button>
                    </div>
                    {saveError && <p className="text-xs text-red-500 text-right mt-0.5">{saveError}</p>}
                  </td>
                </tr>
              )}
              {filteredRows.map((r) => (
                <tr key={r.method_code} className="hover:bg-gray-50">
                  <td className="px-3 py-1.5 text-gray-400 font-mono text-xs">{r.method_code}</td>
                  <td className="px-3 py-1.5">
                    <EditableCell value={r.method_name} onSave={(v) => updateField(r.method_code, "method_name", v)} />
                  </td>
                  <td className="px-3 py-1.5 text-right">
                    <EditableCell value={r.std_minutes} type="number" onSave={(v) => updateField(r.method_code, "std_minutes", v)} />
                  </td>
                  <td className="px-3 py-1.5 text-right">
                    <EditableCell value={r.target_days} type="number" onSave={(v) => updateField(r.method_code, "target_days", v)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

// --- employees tab ---
function EmployeesTab() {
  const [rows, setRows] = useState<EmployeeItem[]>([])
  const [search, setSearch] = useState("")
  const [loading, setLoading] = useState(true)
  const [adding, setAdding] = useState(false)
  const [newRow, setNewRow] = useState({ employee_id: "", employee_name: "", department: "" })
  const [saveError, setSaveError] = useState("")
  const [loadError, setLoadError] = useState<string | null>(null)

  const load = async () => {
    setLoading(true)
    setLoadError(null)
    try {
      const { data } = await api.get<EmployeeItem[]>("/api/v1/admin/employees")
      setRows(data)
    } catch (e) {
      const msg = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setLoadError(msg ?? "加载失败，请检查网络或数据库权限后重试")
    } finally {
      setLoading(false)
    }
  }

  // eslint-disable-next-line react-hooks/set-state-in-effect -- 挂载时拉取数据的标准写法，loading 初值已是 true
  useEffect(() => { load() }, [])

  const updateField = async (id: string, field: "employee_name" | "department", val: string) => {
    const { data } = await api.put<EmployeeItem>(
      `/api/v1/admin/employees/${encodeURIComponent(id)}`,
      { [field]: val },
    )
    setRows((prev) => prev.map((r) => (r.employee_id === id ? data : r)))
  }

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return rows
    return rows.filter(
      (r) =>
        r.employee_id.toLowerCase().includes(q) ||
        (r.employee_name ?? "").toLowerCase().includes(q) ||
        (r.department ?? "").toLowerCase().includes(q)
    )
  }, [rows, search])

  const saveNew = async () => {
    if (!newRow.employee_id.trim()) { setSaveError("员工 ID 不能为空"); return }
    if (!newRow.employee_name.trim()) { setSaveError("员工姓名不能为空"); return }
    setSaveError("")
    try {
      const { data } = await api.post<EmployeeItem>("/api/v1/admin/employees", {
        employee_id: newRow.employee_id.trim(),
        employee_name: newRow.employee_name.trim(),
        department: newRow.department.trim() || null,
      })
      setRows((prev) => [data, ...prev])
      setAdding(false)
      setNewRow({ employee_id: "", employee_name: "", department: "" })
    } catch (e: unknown) {
      const msg = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setSaveError(msg ?? "保存失败")
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap justify-between items-center gap-2">
        <div className="flex items-center gap-3">
          <p className="text-sm text-gray-500">
            共 {rows.length} 名员工{search.trim() ? `（匹配 ${filteredRows.length} 名）` : ""}
          </p>
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索工号 / 姓名 / 部门"
            className="border rounded px-2.5 py-1 text-xs text-gray-700 w-52 focus:outline-none focus:ring-1 focus:ring-indigo-400"
          />
        </div>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => { setAdding(true); setSaveError("") }}>
            <Plus size={14} className="mr-1" /> 新增
          </Button>
          <UploadButton url="/api/v1/admin/employees/upload" onDone={load} />
        </div>
      </div>
      {loading ? (
        <p className="text-sm text-gray-400">加载中…</p>
      ) : loadError ? (
        <div className="text-sm text-red-500 flex items-center gap-3">
          <span>{loadError}</span>
          <Button size="sm" variant="outline" onClick={load}>重试</Button>
        </div>
      ) : (
        <div className="overflow-auto rounded-lg border">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-xs text-gray-500 uppercase">
              <tr>
                <th className="px-3 py-2 text-left w-28">员工 ID</th>
                <th className="px-3 py-2 text-left">姓名</th>
                <th className="px-3 py-2 text-left">部门</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {adding && (
                <tr className="bg-indigo-50">
                  <td className="px-3 py-1.5">
                    <input
                      autoFocus
                      placeholder="员工 ID *"
                      value={newRow.employee_id}
                      onChange={(e) => setNewRow((p) => ({ ...p, employee_id: e.target.value }))}
                      className="border rounded px-1 py-0.5 text-sm w-full focus:outline-none focus:ring-1 focus:ring-indigo-400"
                    />
                  </td>
                  <td className="px-3 py-1.5">
                    <input
                      placeholder="姓名"
                      value={newRow.employee_name}
                      onChange={(e) => setNewRow((p) => ({ ...p, employee_name: e.target.value }))}
                      className="border rounded px-1 py-0.5 text-sm w-full focus:outline-none focus:ring-1 focus:ring-indigo-400"
                    />
                  </td>
                  <td className="px-3 py-1.5">
                    <div className="flex items-center gap-1">
                      <input
                        placeholder="部门"
                        value={newRow.department}
                        onChange={(e) => setNewRow((p) => ({ ...p, department: e.target.value }))}
                        className="border rounded px-1 py-0.5 text-sm w-full focus:outline-none focus:ring-1 focus:ring-indigo-400"
                      />
                      <button onClick={saveNew} className="text-green-600 hover:text-green-700 shrink-0"><Check size={14} /></button>
                      <button onClick={() => { setAdding(false); setSaveError("") }} className="text-gray-400 hover:text-gray-600 shrink-0"><X size={14} /></button>
                    </div>
                    {saveError && <p className="text-xs text-red-500 mt-0.5">{saveError}</p>}
                  </td>
                </tr>
              )}
              {filteredRows.map((r) => (
                <tr key={r.employee_id} className="hover:bg-gray-50">
                  <td className="px-3 py-1.5 text-gray-400 font-mono text-xs">{r.employee_id}</td>
                  <td className="px-3 py-1.5">
                    <EditableCell value={r.employee_name} onSave={(v) => updateField(r.employee_id, "employee_name", v)} />
                  </td>
                  <td className="px-3 py-1.5">
                    <EditableCell value={r.department} onSave={(v) => updateField(r.employee_id, "department", v)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

// ---------- main page ----------
// 鉴权：复用 MDM 统一登录。管理员角色（CMC_LIMS_ADMIN / SYS_ADMIN）直接进入，无需再输密码；
// 已登录但无管理员角色 → 提示无权限；未登录 → AuthGuard 已跳 /login。
export default function AdminPage() {
  const [user, setUser] = useState<AuthUser | null>(null)
  const [checked, setChecked] = useState(false)
  const [tab, setTab] = useState<"methods" | "employees">("methods")

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- localStorage 只能客户端读，挂载后初始化是 SSR 水合安全的标准写法
    if (getToken()) setUser(getUser())
    setChecked(true)
  }, [])

  if (!checked) return null

  if (!isAdmin(user)) {
    return (
      <div className="min-h-[50vh] flex items-center justify-center">
        <div className="bg-white rounded-xl shadow p-8 w-96 space-y-2 text-center">
          <h1 className="text-lg font-semibold text-gray-800">无管理权限</h1>
          <p className="text-sm text-gray-500">
            管理员后台需要「LIMS 管理员」角色，请联系管理员在 MDM Portal 中分配。
          </p>
        </div>
      </div>
    )
  }

  return (
    <div className="max-w-5xl mx-auto px-4 py-8 space-y-6">
      <div className="flex justify-between items-center">
        <div>
          <h1 className="text-xl font-semibold text-gray-900">管理员后台</h1>
          <p className="text-xs text-gray-400 mt-0.5">{user!.full_name || user!.username} · 管理员</p>
        </div>
        <button
          className="text-sm text-gray-400 hover:text-gray-600"
          onClick={async () => { await logout(); window.location.href = withBase("/login") }}
        >
          退出登录
        </button>
      </div>

      <div className="flex gap-1 border-b">
        {(["methods", "employees"] as const).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
              tab === t ? "border-indigo-500 text-indigo-600" : "border-transparent text-gray-500 hover:text-gray-700"
            }`}
          >
            {t === "methods" ? "检验方法" : "检验人员"}
          </button>
        ))}
      </div>

      {tab === "methods" ? <MethodsTab /> : <EmployeesTab />}
    </div>
  )
}
