import React from "react";
import { CircleAlert, RefreshCw, ChevronLeft, ChevronRight } from "lucide-react";

export const dateText = (value) => value ? new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(value)) : "尚无任务";
export function today() { return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10); }
export function daysBefore(day, days) { return new Date(Date.parse(`${day}T00:00:00Z`) - days * 86400000).toISOString().slice(0, 10); }
export function paramsUrl(path, values) { const query = new URLSearchParams(Object.entries(values).filter(([, value]) => value !== "" && value != null)); return `${path}?${query}`; }


export function Loading() { return <div className="admin-loading" role="status" aria-label="正在加载"><div /><div /><div /><span>正在读取记录…</span></div>; }
export function ErrorState({ message, retry }) { return <div className="admin-empty" role="alert"><CircleAlert size={24} /><p>{message}</p><button className="secondary" onClick={retry}><RefreshCw size={16} />重试</button></div>; }
export function Metrics({ items }) { return <dl className="admin-metrics">{items.map(([name, value, unit]) => <div key={name}><dt>{name}</dt><dd>{value.toLocaleString("zh-CN")}<small>{unit}</small></dd></div>)}</dl>; }

export function Pagination({ total, page, pageSize, onPage, onSize, unit = "个账号" }) {
  const last = Math.max(1, Math.ceil(total / pageSize));
  return <div className="admin-pagination"><span>共 {total} {unit}</span><div><label>每页 <select value={pageSize} onChange={(event) => onSize(event.target.value)} aria-label="每页条数">{[20, 50, 100].map((size) => <option key={size} value={size}>{size} 条</option>)}</select></label><button className="secondary" aria-label="上一页" disabled={page <= 1} onClick={() => onPage(page - 1)}><ChevronLeft size={16} /></button><span>{page} / {last}</span><button className="secondary" aria-label="下一页" disabled={page >= last} onClick={() => onPage(page + 1)}><ChevronRight size={16} /></button></div></div>;
}

export function DateFilters({ from, to, setQuery }) {
  const now = today();
  const preset = to === now ? from === now ? "1" : from === daysBefore(now, 6) ? "7" : from === daysBefore(now, 29) ? "30" : "custom" : "custom";
  return <div className="admin-date-filter"><label>使用统计 <select value={preset} onChange={(event) => { const count = Number(event.target.value); if (count) setQuery({ from: daysBefore(now, count - 1), to: now }); }}><option value="1">今天</option><option value="7">最近 7 天</option><option value="30">最近 30 天</option><option value="custom" disabled>自定义</option></select></label><div className="admin-date-inputs"><label><span className="admin-sr">开始日期</span><input type="date" value={from} max={to} onChange={(event) => { if (event.target.value) setQuery({ from: event.target.value }); }} /></label><span>至</span><label><span className="admin-sr">结束日期</span><input type="date" value={to} min={from} onChange={(event) => { if (event.target.value) setQuery({ to: event.target.value }); }} /></label></div><span className="admin-muted">UTC+8 · 最多 366 天</span></div>;
}
