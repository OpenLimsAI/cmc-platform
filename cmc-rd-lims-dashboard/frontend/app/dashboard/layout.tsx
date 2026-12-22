// dashboard 子布局：左侧边栏（日期+检验组筛选）+ 右侧内容区
// dynamic = force-dynamic：禁止静态预渲染，因为侧边栏和各页面均依赖 useSearchParams
export const dynamic = "force-dynamic"

import { Suspense } from "react"
import { DashboardSidebar } from "@/components/dashboard-sidebar"

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex -mx-4 -my-6 min-h-[calc(100vh-3.5rem)]">
      <Suspense>
        <DashboardSidebar />
      </Suspense>
      <main className="flex-1 min-w-0 px-6 py-6 overflow-auto flex flex-col">
        <div className="flex-1">
          <Suspense>{children}</Suspense>
        </div>
        <footer className="mt-10 pt-4 border-t border-gray-100 text-[11px] text-gray-400">
          本系统收集匿名功能使用次数和运行异常，用于改善看板体验。使用统计不关联个人身份，不用于考勤、绩效或人员行为评价。
        </footer>
      </main>
    </div>
  )
}
