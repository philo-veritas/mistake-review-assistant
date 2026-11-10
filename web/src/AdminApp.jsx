import React, { useEffect, useRef, useState } from "react";
import { BookOpenCheck, Users, ChartColumn, LogOut, Plus, Search, ChevronLeft, ChevronRight, ChevronDown, Copy, Menu, RefreshCw, CircleAlert } from "lucide-react";
import AdminAccountDialog from "./AdminAccountDialog.jsx";
import { useAdminResource } from "./adminApi.js";
import "./admin.css";

const GROUPS = { completed: "已完成", processing: "处理中", attention: "需关注", waiting: "待继续" };
const STUDENT_STATES = { analyzing: "分析中", illustrating: "配图中", ready: "可导出", failed: "分析失败", illustration_failed: "配图失败" };
const dateText = (value) => value ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(value)) : "尚无任务";
function today() { return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10); }
function daysBefore(day, days) { return new Date(Date.parse(`${day}T00:00:00Z`) - days * 86400000).toISOString().slice(0, 10); }
function paramsUrl(path, values) { const query = new URLSearchParams(Object.entries(values).filter(([, value]) => value !== "" && value != null)); return `${path}?${query}`; }

function Status({ disabled }) { return <span className={`admin-badge ${disabled ? "muted" : "success"}`}>{disabled ? "停用" : "启用"}</span>; }
function Loading() { return <div className="admin-loading" role="status" aria-label="正在加载"><div /><div /><div /><span>正在读取账号与任务记录…</span></div>; }
function ErrorState({ message, retry }) { return <div className="admin-empty" role="alert"><CircleAlert size={24} /><p>{message}</p><button className="secondary" onClick={retry}><RefreshCw size={16} />重试</button></div>; }
function Metrics({ items }) { return <dl className="admin-metrics">{items.map(([name, value, unit]) => <div key={name}><dt>{name}</dt><dd>{value.toLocaleString("zh-CN")}<small>{unit}</small></dd></div>)}</dl>; }

function Pagination({ total, page, pageSize, onPage, onSize, unit = "个账号" }) {
  const last = Math.max(1, Math.ceil(total / pageSize));
  return <div className="admin-pagination"><span>共 {total} {unit}</span><div><label>每页 <select value={pageSize} onChange={(event) => onSize(event.target.value)} aria-label="每页条数">{[20, 50, 100].map((size) => <option key={size} value={size}>{size} 条</option>)}</select></label><button className="secondary" aria-label="上一页" disabled={page <= 1} onClick={() => onPage(page - 1)}><ChevronLeft size={16} /></button><span>{page} / {last}</span><button className="secondary" aria-label="下一页" disabled={page >= last} onClick={() => onPage(page + 1)}><ChevronRight size={16} /></button></div></div>;
}

function DateFilters({ from, to, setQuery }) {
  const now = today();
  const preset = to === now ? from === now ? "1" : from === daysBefore(now, 6) ? "7" : from === daysBefore(now, 29) ? "30" : "custom" : "custom";
  return <div className="admin-date-filter"><label>使用统计 <select value={preset} onChange={(event) => { const count = Number(event.target.value); if (count) setQuery({ from: daysBefore(now, count - 1), to: now }); }}><option value="1">今天</option><option value="7">最近 7 天</option><option value="30">最近 30 天</option><option value="custom" disabled>自定义</option></select></label><div className="admin-date-inputs"><label><span className="admin-sr">开始日期</span><input type="date" value={from} max={to} onChange={(event) => { if (event.target.value) setQuery({ from: event.target.value }); }} /></label><span>至</span><label><span className="admin-sr">结束日期</span><input type="date" value={to} min={from} onChange={(event) => { if (event.target.value) setQuery({ to: event.target.value }); }} /></label></div><span className="admin-muted">UTC+8 · 最多 366 天</span></div>;
}

function AccountTable({ data, query, setQuery, viewAccount, overview = false }) {
  const page = Number(query.get("page") || 1), pageSize = Number(query.get("page_size") || 20);
  return <div className="admin-table-surface"><table className="admin-table admin-accounts"><thead><tr><th>用户名</th><th>类型</th><th>状态</th><th className="number">创建任务</th><th className="number">已完成</th><th className={overview ? "number" : ""} title={overview ? undefined : "全部时间内的最近任务"}>{overview ? "需关注" : "最近任务"}</th><th>操作</th></tr></thead><tbody>{data.accounts.map((account) => <tr key={account.id}>
    <td data-label="用户名"><a href={`/admin/accounts/${account.id}?${query}`} onClick={(event) => viewAccount(event, account.id)} title={account.username}>{account.username}</a><small>创建于 {dateText(account.created_at)}</small></td>
    <td data-label="类型">{account.account_type === "teacher" ? "教师" : "学生"}</td><td data-label="状态"><Status disabled={account.disabled} /></td>
    <td data-label="创建任务" className="number">{account.task_count}</td><td data-label="已完成" className="number">{account.completed_count}</td><td data-label={overview ? "需关注" : "最近任务"} className={overview ? "number" : ""}>{overview ? account.attention_count : dateText(account.last_task_at)}</td>
    <td className="admin-row-action"><a href={`/admin/accounts/${account.id}?${query}`} onClick={(event) => viewAccount(event, account.id)}>查看详情</a></td>
  </tr>)}</tbody></table>{!data.accounts.length && <div className="admin-empty"><p>{data.total ? "这一页没有账号，请返回上一页。" : "没有符合条件的账号。"}</p><button className="secondary" onClick={() => setQuery({ q: "", account_type: "", disabled: "", page: "1" })}>清除筛选</button></div>}<Pagination total={data.total} page={page} pageSize={pageSize} onPage={(value) => setQuery({ page: String(value) }, false)} onSize={(value) => setQuery({ page_size: value })} /></div>;
}

function Tasks({ account, dates, query, setQuery, revision, onAuthExpired, retry }) {
  const [expanded, setExpanded] = useState(null);
  const page = Number(query.get("task_page") || 1), pageSize = Number(query.get("task_size") || 20);
  const url = paramsUrl(`/api/admin/accounts/${account.id}/tasks`, { ...dates, q: query.get("task_q"), status: query.get("task_status"), page, page_size: pageSize });
  const state = useAdminResource(url, revision, onAuthExpired);
  return <section className="admin-records"><h2>作业记录</h2><div className="admin-filter-row"><label><span className="admin-sr">任务状态</span><select value={query.get("task_status") || ""} onChange={(event) => setQuery({ task_status: event.target.value })}><option value="">全部状态</option>{Object.entries(GROUPS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label><label className="admin-search"><Search size={18} /><input type="search" aria-label="搜索主题或任务编号" placeholder="搜索主题或任务编号" maxLength={100} value={query.get("task_q") || ""} onChange={(event) => setQuery({ task_q: event.target.value })} /></label></div>
    {state.loading ? <Loading /> : state.error ? <ErrorState message={state.error} retry={retry} /> : <div className="admin-table-surface"><table className="admin-table admin-tasks"><thead><tr><th>创建时间</th><th>作业主题</th><th>数量与进度</th><th>状态</th><th>操作</th></tr></thead><tbody>{state.data.tasks.map((task) => <React.Fragment key={task.id}><tr><td data-label="创建时间">{dateText(task.created_at)}</td><td data-label="作业主题">{task.topic}</td><td data-label="数量与进度">{task.account_type === "teacher" ? `有效 ${task.valid}／计划 ${task.planned} 份` : `${task.pages} 页`}</td><td data-label="状态"><span className={`admin-badge ${task.status === "completed" ? "success" : task.status === "attention" ? "warning" : "muted"}`}>{task.account_type === "student" ? STUDENT_STATES[task.business_status] || GROUPS[task.status] : GROUPS[task.status]}</span></td><td><button className="admin-link" aria-expanded={expanded === task.id} onClick={() => setExpanded(expanded === task.id ? null : task.id)}>{expanded === task.id ? "收起" : "展开"}</button></td></tr>{expanded === task.id && <tr className="admin-task-expanded"><td colSpan={5}><div><span>{task.subject} · {task.grade}</span><span className="admin-task-id">任务编号：{task.id}</span></div>{task.account_type === "teacher" && <p>有效 {task.valid} · 待核查 {task.needs_review} · 失败 {task.failed} · 待上传 {task.pending} · 处理中 {task.processing} · 排除 {task.excluded}</p>}{task.status === "attention" && <p className="admin-attention"><CircleAlert size={16} />{task.account_type === "teacher" ? "此批次有待核查、失败或报告未生成的问题，请由教师继续处理。" : task.business_status === "illustration_failed" ? "部分配图未完成，请由学生重试配图。" : "分析未完成，请由学生检查图片后重试。"}</p>}</td></tr>}</React.Fragment>)}</tbody></table>{!state.data.tasks.length && <div className="admin-empty"><p>此时间范围或筛选条件内没有任务。</p></div>}<Pagination total={state.data.total} unit="个任务" page={page} pageSize={pageSize} onPage={(value) => setQuery({ task_page: String(value) }, false)} onSize={(value) => setQuery({ task_size: value })} /></div>}
  </section>;
}

function UsageChart({ daily, kind }) {
  const maximum = Math.max(1, ...daily.map((day) => Math.max(day.teacher, day.student)));
  return <section className="admin-trend"><div className="admin-section-heading"><h2>每日新建任务</h2><div className="admin-legend">{kind !== "student" && <span><i className="teacher" />教师批次</span>}{kind !== "teacher" && <span><i className="student" />学生作业</span>}</div></div><div className="admin-chart" role="img" aria-label="每日新建任务柱状图，精确数量见下方每日数据表。">{daily.map((day) => <div className="admin-day" key={day.day} title={`${day.day}：教师 ${day.teacher} 批，学生 ${day.student} 次`}><div className="admin-bars">{kind !== "student" && <i className="teacher" style={{ height: `${day.teacher / maximum * 100}%` }} />}{kind !== "teacher" && <i className="student" style={{ height: `${day.student / maximum * 100}%` }} />}</div></div>)}</div><div className="admin-chart-dates"><span>{daily[0]?.day}</span><span>{daily.at(-1)?.day}</span></div><details className="admin-daily-table"><summary>查看每日数据</summary><table className="admin-table"><thead><tr><th>日期</th>{kind !== "student" && <th>教师批次</th>}{kind !== "teacher" && <th>学生作业</th>}</tr></thead><tbody>{daily.map((day) => <tr key={day.day}><td>{day.day}</td>{kind !== "student" && <td>{day.teacher}</td>}{kind !== "teacher" && <td>{day.student}</td>}</tr>)}</tbody></table></details></section>;
}

export default function AdminApp({ currentUser, onLogout, onAuthExpired }) {
  const [location, setLocation] = useState(() => ({ path: window.location.pathname.replace(/\/$/, ""), search: window.location.search }));
  const [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState(null);
  const [toast, setToast] = useState("");
  const [navOpen, setNavOpen] = useState(false);
  const actions = useRef(null);
  const query = new URLSearchParams(location.search);
  const accountId = location.path.match(/^\/admin\/accounts\/([^/]+)$/)?.[1];
  const overview = location.path === "/admin/usage";
  const dates = { from: query.get("from") || daysBefore(today(), 29), to: query.get("to") || today() };
  const listParams = { ...dates, q: query.get("q"), account_type: query.get("account_type"), disabled: query.get("disabled"), sort: overview ? "tasks" : query.get("sort") || "created", page: query.get("page") || "1", page_size: query.get("page_size") || "20" };
  const url = accountId ? paramsUrl(`/api/admin/accounts/${accountId}`, dates) : paramsUrl("/api/admin/accounts", listParams);
  const state = useAdminResource(url, revision, onAuthExpired);
  const usage = useAdminResource(overview ? paramsUrl("/api/admin/usage", { ...dates, account_type: query.get("account_type") }) : null, revision, onAuthExpired);
  const refresh = () => setRevision((value) => value + 1);

  useEffect(() => {
    const change = () => { setDialog(null); setNavOpen(false); setLocation({ path: window.location.pathname.replace(/\/$/, ""), search: window.location.search }); };
    window.addEventListener("popstate", change);
    return () => window.removeEventListener("popstate", change);
  }, []);
  useEffect(() => { if (!toast) return undefined; const timer = setTimeout(() => setToast(""), 5000); return () => clearTimeout(timer); }, [toast]);

  function navigate(path, search = location.search) {
    window.history.pushState(null, "", `${path}${search}`);
    setLocation({ path, search }); setDialog(null); setNavOpen(false); window.scrollTo(0, 0);
  }
  function route(event, path, search) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault(); navigate(path, search);
  }
  function setQuery(values, resetPage = true) {
    const next = new URLSearchParams(location.search);
    if (resetPage) {
      if (!Object.keys(values).every((key) => key.startsWith("task_"))) next.delete("page");
      next.delete("task_page");
    }
    for (const [key, value] of Object.entries(values)) value ? next.set(key, value) : next.delete(key);
    const search = `?${next}`;
    window.history.replaceState(null, "", `${location.path}${search}`);
    setLocation({ ...location, search });
  }
  const viewAccount = (event, id) => route(event, `/admin/accounts/${id}`);
  function openAction(action, account) {
    if (actions.current) {
      actions.current.open = false;
      actions.current.querySelector("summary").focus();
    }
    setDialog({ action, account });
  }
  async function copyUsername(username) {
    try { await navigator.clipboard.writeText(username); setToast("用户名已复制。"); }
    catch { setToast("未能复制，请选中用户名后手动复制。"); }
  }

  const account = state.data?.account;
  return <div className="admin-shell">
    <header className="admin-topbar"><div className="admin-brand"><BookOpenCheck size={30} /><strong>错题分层作业</strong><span>管理后台</span></div><div className="admin-top-actions"><span>{currentUser.username}</span><button className="admin-link" onClick={onLogout}><LogOut size={16} />退出</button><button className="admin-icon-button admin-menu-toggle" aria-label="展开导航" aria-expanded={navOpen} onClick={() => setNavOpen(!navOpen)}><Menu size={22} /></button></div></header>
    <nav className={`admin-sidebar ${navOpen ? "open" : ""}`} aria-label="管理后台导航"><a href="/admin/accounts" aria-current={!overview ? "page" : undefined} onClick={(event) => route(event, "/admin/accounts", "")}><Users size={21} />账号管理</a><a href="/admin/usage" aria-current={overview ? "page" : undefined} onClick={(event) => route(event, "/admin/usage", "")}><ChartColumn size={21} />使用概览</a></nav>
    <main className="admin-main">
      {accountId ? <>
        <a className="admin-back" href={`/admin/accounts${location.search}`} onClick={(event) => route(event, "/admin/accounts")}><ChevronLeft size={16} />账号管理</a>
        {state.loading ? <Loading /> : state.error ? <ErrorState message={state.error} retry={refresh} /> : <>
          <div className="admin-heading"><div><div className="admin-account-title"><h1>{account.username}</h1><span className="admin-badge muted">{account.account_type === "teacher" ? "教师" : "学生"}</span><Status disabled={account.disabled} /></div><p className="admin-account-meta">创建于 {dateText(account.created_at)}<button className="admin-link" onClick={() => copyUsername(account.username)}><Copy size={14} />复制用户名</button></p></div><details className="admin-account-menu" ref={actions}><summary className="secondary">账号操作<ChevronDown size={16} /></summary><div><button onClick={() => openAction("password", account)}>重置密码</button><button className={account.disabled ? "" : "danger-text"} onClick={() => openAction(account.disabled ? "enable" : "disable", account)}>{account.disabled ? "启用账号" : "停用账号"}</button></div></details></div>
          <section className="admin-account-summary"><h2>使用情况</h2><DateFilters {...dates} setQuery={setQuery} /><Metrics items={account.account_type === "teacher" ? [["创建批次", account.task_count, "批"], ["已生成报告", account.completed_count, "批"], ["有效作业", account.valid_count, "份"], ["待核查", account.needs_review_count, "份"]] : [["提交作业", account.task_count, "次"], ["已就绪作业", account.completed_count, "次"], ["上传页数", account.page_count, "页"], ["需关注作业", account.attention_count, "次"]]} /></section>
          <Tasks key={accountId} account={account} dates={dates} query={query} setQuery={setQuery} revision={revision} onAuthExpired={onAuthExpired} retry={refresh} />
        </>}
      </> : <>
        <div className="admin-heading"><div><h1>{overview ? "使用概览" : "账号管理"}</h1><p>{overview ? "查看整体任务量、完成情况和账号用量。" : "查看教师、学生账号及其作业使用情况。"}</p></div>{!overview && <button className="primary" onClick={() => setDialog({ action: "create" })}><Plus size={18} />创建账号</button>}</div>
        {!overview && state.data && <div className="admin-account-totals"><span>全部 <strong>{state.data.totals.total}</strong></span><span>教师 <strong>{state.data.totals.teacher}</strong></span><span>学生 <strong>{state.data.totals.student}</strong></span><span>已停用 <strong>{state.data.totals.disabled}</strong></span></div>}
        <div className="admin-filter-row">{!overview && <label className="admin-search"><Search size={18} /><input aria-label="搜索用户名" type="search" placeholder="搜索用户名" maxLength={64} value={query.get("q") || ""} onChange={(event) => setQuery({ q: event.target.value })} /></label>}<label><span className="admin-sr">账号类型</span><select value={query.get("account_type") || ""} onChange={(event) => setQuery({ account_type: event.target.value })}><option value="">全部类型</option><option value="teacher">教师</option><option value="student">学生</option></select></label>{!overview && <><label><span className="admin-sr">账号状态</span><select value={query.get("disabled") || ""} onChange={(event) => setQuery({ disabled: event.target.value })}><option value="">全部状态</option><option value="false">启用</option><option value="true">停用</option></select></label><label><span className="admin-sr">排序方式</span><select value={query.get("sort") || "created"} onChange={(event) => setQuery({ sort: event.target.value })}><option value="created">最新创建</option><option value="tasks">任务量最多</option><option value="recent">最近有任务</option></select></label></>}</div>
        <DateFilters {...dates} setQuery={setQuery} />
        {overview && (usage.loading ? <Loading /> : usage.error ? <ErrorState message={usage.error} retry={refresh} /> : <><Metrics items={[["有任务的账号", usage.data.summary.active_accounts, "个"], ["创建任务", usage.data.summary.task_count, "个"], ["已完成任务", usage.data.summary.completed_count, "个"], ["需关注任务", usage.data.summary.attention_count, "个"]]} />{query.get("account_type") === "teacher" && <p className="admin-muted">有效作业：{usage.data.summary.valid_count} 份</p>}{query.get("account_type") === "student" && <p className="admin-muted">上传页数：{usage.data.summary.page_count} 页</p>}<UsageChart daily={usage.data.daily} kind={query.get("account_type")} />{usage.data.unassigned_tasks > 0 && <p className="admin-notice">此期间有 {usage.data.unassigned_tasks} 个未归属历史任务，未计入账号用量。</p>}<h2>账号用量</h2></>)}
        {state.loading ? <Loading /> : state.error ? <ErrorState message={state.error} retry={refresh} /> : state.data.totals.total === 0 ? <div className="admin-empty"><Users size={30} /><h2>还没有教师或学生账号</h2><button className="primary" onClick={() => setDialog({ action: "create" })}><Plus size={16} />创建账号</button></div> : <AccountTable data={state.data} query={query} setQuery={setQuery} viewAccount={viewAccount} overview={overview} />}
      </>}
      <p className="admin-scope">按任务创建时间统计，结果为当前状态；最近任务显示全部时间内的最近记录。<br />统计教师批量任务与学生作业；演示及历史兼容接口不计入。</p>
    </main>
    {toast && <div className="admin-toast" role="status">{toast}</div>}
    {dialog && <AdminAccountDialog {...dialog} onClose={() => setDialog(null)} onChanged={(message) => { setToast(message); refresh(); }} onView={(id) => navigate(`/admin/accounts/${id}`)} onAuthExpired={onAuthExpired} />}
  </div>;
}
