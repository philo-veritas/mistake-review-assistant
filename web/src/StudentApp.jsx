import { useEffect, useRef, useState } from "react";
import { BookOpenCheck, Check, Download, FileImage, House, Image, LoaderCircle, Plus, RefreshCw, Trash2, Upload, LogOut } from "lucide-react";
import { compressedDataUrl } from "./imageCompression.js";
import { TIERS, optionLabel, downloadReport } from "./worksheetExport.js";
import MathText from "./StudentMathText.jsx";
import StudentStageReview from "./StudentStageReview.jsx";
import "./student.css";

const LABELS = { analyzing: "分析中", illustrating: "配图中", ready: "已完成", failed: "分析失败", illustration_failed: "配图失败" };
const ANSWERS = { correct: "正确", wrong: "错误", unanswered: "未作答", unreadable: "未判读" };
const GRADES = ["一年级", "二年级", "三年级", "四年级", "五年级", "六年级", "初一", "初二", "初三", "高一", "高二", "高三"];
const SUBJECTS = ["数学", "语文", "英语", "科学", "物理", "化学", "生物"];
const DEFAULT_META = { subject: "数学", grade: "六年级", homework_topic: "" };
const API = "/api/student/homework";

function readPage() {
  const query = new URLSearchParams(location.search);
  const stage = query.get("view") === "stage-review";
  return {
    id: stage ? null : query.get("id"), stage,
    question: Number(query.get("question")) || null, fromStage: query.get("from") === "stage-review",
  };
}

async function request(path, body) {
  const response = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await response.json().catch(() => { throw new Error("服务暂时不可用，请稍后重试。"); });
  if (!response.ok) throw new Error(data.detail || data.error || "请求失败，请稍后重试。");
  return data;
}

function Practice({ report, tier, onTier }) {
  return <section className="student-practice" aria-labelledby="practice-title">
    <div className="student-section-heading"><h2 id="practice-title">分层练习</h2><span>{Object.values(report.layered_homework).reduce((count, layer) => count + layer.questions.length, 0)} 道题</span></div>
    <div className="student-tiers" role="tablist" aria-label="练习层级">
      {Object.entries(TIERS).map(([key, item]) => <button key={key} role="tab" id={`student-tab-${key}`} aria-controls="student-practice-panel" aria-selected={tier === key} tabIndex={tier === key ? 0 : -1} onClick={() => onTier(key)} onKeyDown={(event) => {
        const keys = Object.keys(TIERS);
        const next = event.key === "ArrowRight" ? (keys.indexOf(key) + 1) % 3 : event.key === "ArrowLeft" ? (keys.indexOf(key) + 2) % 3 : event.key === "Home" ? 0 : event.key === "End" ? 2 : null;
        if (next !== null) { event.preventDefault(); onTier(keys[next]); event.currentTarget.parentElement.children[next].focus(); }
      }}>
        <strong>{item.title}</strong><span>{item.subtitle}</span><small>{report.layered_homework[key].questions.length} 题</small>
      </button>)}
    </div>
    <div id="student-practice-panel" role="tabpanel" aria-labelledby={`student-tab-${tier}`} className="student-question-list">
      {report.layered_homework[tier].questions.map((question, index) => <article className="student-question" key={`${tier}:${index}`}>
        <header><span className="student-question-number">{String(index + 1).padStart(2, "0")}</span><span>{question.question_type} · {question.knowledge_point}</span></header>
        <div className="student-stem"><MathText>{question.question_content}</MathText></div>
        {question.options.length > 0 && <ul className="student-options">{question.options.map((option, number) => <li key={number}><MathText>{optionLabel(option, number)}</MathText></li>)}</ul>}
        {question.illustration_required && <div className="student-illustration">
          {question.illustration_url ? <img src={question.illustration_url} alt={`${tier} 层第 ${index + 1} 题图示`} /> : <div role="status">
            {question.illustration_status === "failed" ? <Image size={24} /> : <LoaderCircle className="spin" size={24} />}
            <span>{question.illustration_status === "failed" ? "配图失败" : question.illustration_status === "generating" ? "正在生成题目图示" : "等待生成题目图示"}</span>
          </div>}
        </div>}
        <details className="student-answer"><summary>答案与解析</summary><p><b>答案：</b><MathText>{question.answer}</MathText></p><p><MathText>{question.analysis}</MathText></p></details>
      </article>)}
    </div>
  </section>;
}

export default function StudentApp({ currentUser, onLogout }) {
  useEffect(() => { document.title = "学生作业本 · 错题分层作业"; }, []);
  const [page, setPage] = useState(readPage);
  const { id: activeId, stage, question, fromStage } = page;
  const [originalsOpen, setOriginalsOpen] = useState(() => Boolean(question));
  const [work, setWork] = useState(null);
  const [recent, setRecent] = useState([]);
  const [files, setFiles] = useState([]);
  const [meta, setMeta] = useState(DEFAULT_META);
  const [tier, setTier] = useState("A");
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [exporting, setExporting] = useState(null);
  const [refresh, setRefresh] = useState(0);
  const fileInput = useRef(null);
  const originalTarget = useRef(null);
  const urls = useRef(new Set());
  const actionLock = useRef(false);
  const current = work?.id === activeId ? work : null;
  const report = current?.report;
  const processing = current?.status === "analyzing" || current?.status === "illustrating";
  const uploading = !activeId || current?.status === "failed";

  function clearFiles() {
    urls.current.forEach((url) => URL.revokeObjectURL(url));
    urls.current.clear();
    setFiles([]);
  }

  useEffect(() => () => urls.current.forEach((url) => URL.revokeObjectURL(url)), []);
  useEffect(() => {
    if (report) clearFiles();
  }, [Boolean(report)]);

  useEffect(() => {
    let cancelled = false;
    request(API).then((data) => { if (!cancelled) { setRecent(data.homework); setHistoryError(""); } })
      .catch((exc) => { if (!cancelled) setHistoryError(exc.message); });
    return () => { cancelled = true; };
  }, [activeId, current?.status, refresh]);

  useEffect(() => {
    const changed = () => {
      const next = readPage();
      setPage(next);
      setOriginalsOpen(Boolean(next.question));
      setError("");
      setLoadError("");
      clearFiles();
    };
    window.addEventListener("popstate", changed);
    return () => window.removeEventListener("popstate", changed);
  }, []);

  useEffect(() => {
    if (!activeId) return;
    let cancelled = false;
    let timer;
    async function poll() {
      try {
        const data = await request(`${API}/${encodeURIComponent(activeId)}`);
        if (cancelled) return;
        setWork(data);
        setLoadError("");
        if (data.status === "failed") setMeta(data.meta);
        if (data.status === "analyzing" || data.status === "illustrating") timer = setTimeout(poll, 1500);
      } catch (exc) {
        if (!cancelled) setLoadError(exc.message);
      }
    }
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [activeId, refresh]);

  useEffect(() => {
    if (!stage && question && report) originalTarget.current?.focus();
  }, [stage, activeId, question, Boolean(report)]);

  function moveTo(next, replace = false) {
    const url = new URL(location.href);
    for (const [name, value] of Object.entries({
      id: next.id, view: next.stage && "stage-review", question: next.question, from: next.fromStage && "stage-review",
    })) {
      if (value) url.searchParams.set(name, value); else url.searchParams.delete(name);
    }
    if (replace) history.replaceState(null, "", url);
    else history.pushState(null, "", url);
    setPage(next);
    setOriginalsOpen(Boolean(next.question));
  }

  function navigate(id, options = {}) {
    if (busy || exporting !== null) return;
    if (id || !stage) clearFiles();
    moveTo({ id, ...options });
    setRefresh((value) => value + 1);
    setWork(null);
    setTier("A");
    setError("");
    setLoadError("");
    if (!id) setMeta(DEFAULT_META);
  }

  function navigateStage() {
    if (!stage && !busy && exporting === null) moveTo({ stage: true });
  }

  function addFiles(selected) {
    if (actionLock.current) return;
    const incoming = Array.from(selected);
    if (incoming.some((file) => !["image/jpeg", "image/png", "image/webp"].includes(file.type))) {
      setError("请选择 JPEG、PNG 或 WebP 图片。"); return;
    }
    if (files.length + incoming.length > 6) { setError("同一次作业最多上传 6 张图片。"); return; }
    if (incoming.some((file) => file.size > 15 * 1024 * 1024)) { setError("单张原图不能超过 15 MiB，请先缩小图片。"); return; }
    const added = incoming.map((file) => {
      const preview = URL.createObjectURL(file);
      urls.current.add(preview);
      return { file, preview, id: crypto.randomUUID() };
    });
    setFiles((previous) => [...previous, ...added]);
    setError("");
  }

  async function analyze(event) {
    event.preventDefault();
    if (actionLock.current || !files.length) return;
    actionLock.current = true;
    setBusy(true); setError("");
    try {
      const images = [];
      for (const [index, file] of files.entries()) {
        setProgress(`正在处理图片 ${index + 1}/${files.length}`);
        images.push({ url: await compressedDataUrl(file, false) });
      }
      setProgress("正在上传作业");
      const data = await request(API, { meta, files: images, ...(current?.status === "failed" ? { retry_id: current.id } : {}) });
      setWork(data); moveTo({ id: data.id }, true); setTier("A");
      setRefresh((value) => value + 1);
    } catch (exc) { setError(exc.message); }
    finally { actionLock.current = false; setBusy(false); setProgress(""); }
  }

  async function retryImages() {
    if (actionLock.current) return;
    actionLock.current = true; setBusy(true); setError("");
    try {
      const data = await request(`${API}/${current.id}/retry-illustrations`, {});
      setWork(data); setRefresh((value) => value + 1);
    } catch (exc) { setError(exc.message); }
    finally { actionLock.current = false; setBusy(false); }
  }

  async function download(answers) {
    if (actionLock.current || current?.status !== "ready") return;
    actionLock.current = true; setExporting(answers); setError("");
    try { await downloadReport(current.id, report, answers, true); }
    catch (exc) { setError(exc.message); }
    finally { actionLock.current = false; setExporting(null); }
  }

  const illustrated = report ? Object.values(report.layered_homework).flatMap((layer) => layer.questions).filter((q) => q.illustration_required) : [];
  return <div className="student-shell">
    <header className="student-topbar student-workspace-topbar">
      <a className="brand student-brand" href="/student"><span className="brand-mark"><BookOpenCheck size={22} /></span><span><strong>错题分层作业</strong><small>学生作业本</small></span></a>
      <nav className="student-workspace-nav" aria-label="学生作业本">
        <button type="button" aria-current={!stage && !fromStage ? "page" : undefined} disabled={busy || exporting !== null} onClick={() => { if (stage || fromStage) navigate(null); }}>我的作业</button>
        <button type="button" aria-current={stage || fromStage ? "page" : undefined} disabled={busy || exporting !== null} onClick={navigateStage}>阶段复盘</button>
      </nav>
      <div className="student-top-actions"><span className="account-name">{currentUser?.username}</span><button className="student-teacher-link" onClick={onLogout}><LogOut size={15} />退出</button><a className="student-teacher-link" href="/"><House size={15} />返回首页</a></div>
    </header>
    <StudentStageReview active={stage} grades={GRADES} subjects={SUBJECTS} defaults={DEFAULT_META}
      openWork={(id, question) => navigate(id, { fromStage: true, question })} />
    {!stage && <div className="student-layout">
      <main className="student-main">
        {fromStage && <button className="student-stage-link student-stage-back" onClick={navigateStage}>返回阶段复盘</button>}
        <div className="student-page-heading"><div><span className="student-eyebrow">{report ? `${report.class_info.grade} · ${report.class_info.subject}` : "单次作业"}</span><h1>{report?.homework_topic || "我的作业"}</h1></div>{activeId && <button className="secondary" disabled={busy || exporting !== null} onClick={() => navigate(null)}><Plus size={16} />新作业</button>}</div>
        <ol className="student-steps" aria-label="作业进度">{["上传作业", "作业分析", "分层练习", "导出"].map((label, index) => <li key={label} className={index === (uploading ? 0 : !report ? 1 : current.status !== "ready" ? 2 : 3) ? "active" : ""}><span>{String(index + 1).padStart(2, "0")}</span>{label}</li>)}</ol>
        {error && <div className="student-error" role="alert">{error}</div>}
        {loadError && <div className="student-error" role="alert"><span>{loadError}</span><button className="secondary" onClick={() => setRefresh((value) => value + 1)}><RefreshCw size={15} />重试读取</button></div>}
        {current?.error && <div className="student-error" role="alert"><span>{current.error}</span>{current.status === "illustration_failed" && <button className="secondary" disabled={busy} onClick={retryImages}><RefreshCw className={busy ? "spin" : ""} size={15} />重试配图</button>}</div>}
        {uploading && <form className="student-upload" onSubmit={analyze}>
          <div className="student-fields"><label>年级<select value={meta.grade} disabled={busy} onChange={(event) => setMeta({ ...meta, grade: event.target.value })}>{GRADES.map((grade) => <option key={grade}>{grade}</option>)}</select></label><label>学科<select value={meta.subject} disabled={busy} onChange={(event) => setMeta({ ...meta, subject: event.target.value })}>{SUBJECTS.map((subject) => <option key={subject}>{subject}</option>)}</select></label><label className="student-topic">作业主题（选填）<input value={meta.homework_topic} maxLength={240} disabled={busy} placeholder="自动识别" onChange={(event) => setMeta({ ...meta, homework_topic: event.target.value })} /></label></div>
          <div className="student-upload-zone" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); addFiles(event.dataTransfer.files); }}><FileImage size={34} /><strong>本次作业图片</strong><span>同一份作业 · {files.length}/6 页</span><button type="button" className="secondary" disabled={busy || files.length >= 6} onClick={() => fileInput.current.click()}><Plus size={16} />选择作业图片</button><input ref={fileInput} type="file" multiple accept="image/jpeg,image/png,image/webp" aria-label="作业图片" hidden onChange={(event) => { addFiles(event.target.files); event.target.value = ""; }} /></div>
          {files.length > 0 && <ol className="student-files">{files.map((item, index) => <li key={item.id}><img src={item.preview} alt={`作业第 ${index + 1} 页`} /><div><strong>第 {index + 1} 页</strong><span>{item.file.name}</span></div><button type="button" className="close-button" title={`移除第 ${index + 1} 页`} aria-label={`移除第 ${index + 1} 页`} disabled={busy} onClick={() => { URL.revokeObjectURL(item.preview); urls.current.delete(item.preview); setFiles((previous) => previous.filter((file) => file.id !== item.id)); }}><Trash2 size={16} /></button></li>)}</ol>}
          <div className="student-upload-footer"><span role="status">{progress || (files.length ? `已选择 ${files.length} 页` : "尚未选择图片")}</span><button className="primary" disabled={busy || !files.length}>{busy ? <LoaderCircle className="spin" size={17} /> : <Upload size={17} />}{current?.status === "failed" ? "重新分析" : "开始分析"}</button></div>
        </form>}
        {activeId && !current && !loadError && <div className="student-processing" role="status"><LoaderCircle className="spin" size={25} /><h2>正在读取作业</h2></div>}
        {current?.status === "analyzing" && <div className="student-processing" role="status"><LoaderCircle className="spin" size={30} /><h2>正在分析本次作业</h2><p>{current.image_count} 页作业已上传</p></div>}
        {report && <>
          <section className="student-analysis"><div className="student-section-heading"><h2>本次作业分析</h2><span>{report.original_questions.length} 道原题</span></div><p className="student-summary"><MathText>{report.summary}</MathText></p><div className="student-counts">{Object.entries(ANSWERS).map(([key, label]) => <div key={key} className={key}><strong>{report.counts[key]}</strong><span>{label}</span></div>)}</div>
            <details className="student-originals" open={originalsOpen} onToggle={(event) => setOriginalsOpen(event.currentTarget.open)}>
              <summary>逐题分析</summary>
              <ol>{report.original_questions.map((original, index) => <li key={index}
                ref={question === index + 1 ? originalTarget : null} tabIndex={question === index + 1 ? -1 : undefined}>
                <div className="student-original-heading"><b>第 {index + 1} 题</b><span className={`student-result ${original.status}`}>{ANSWERS[original.status]}</span></div>
                <p><MathText>{original.question_content}</MathText></p>
                <p className="student-own-answer">你的答案：<MathText>{original.student_answer || "未识别到作答"}</MathText></p>
                <p>参考答案：<MathText>{original.reference_answer || "暂无法可靠判断"}</MathText></p>
                <p><MathText>{original.explanation}</MathText></p>
              </li>)}</ol>
            </details>
          </section>
          <section className="student-suggestions"><h2>接下来练什么</h2><ol>{report.learning_suggestions.map((suggestion, index) => <li key={index}><MathText>{suggestion}</MathText></li>)}</ol></section>
          {current.status === "illustrating" && <div className="student-image-progress" role="status"><LoaderCircle className="spin" size={17} /><span>题目配图 {illustrated.filter((q) => q.illustration_url).length}/{illustrated.length}</span></div>}
          <Practice report={report} tier={tier} onTier={setTier} />
          <section className="student-export" aria-label="导出作业"><div><h2>导出作业</h2><span>{current.status === "ready" ? <><Check size={15} />练习已就绪</> : "等待题目配图完成"}</span></div><div className="student-export-actions">{[false, true].map((answers) => <button className={answers ? "secondary" : "primary"} key={String(answers)} disabled={processing || current.status !== "ready" || exporting !== null || busy} onClick={() => download(answers)}>{exporting === answers ? <LoaderCircle className="spin" size={17} /> : <Download size={17} />}{answers ? "答案解析 PDF" : "练习 PDF"}</button>)}</div></section>
        </>}
      </main>
      <aside className="student-history" aria-label="作业记录"><div className="student-section-heading"><h2>作业记录</h2><button className="close-button" title="刷新作业记录" aria-label="刷新作业记录" onClick={() => setRefresh((value) => value + 1)}><RefreshCw size={15} /></button></div>{historyError ? <p role="alert">{historyError}</p> : recent.length === 0 ? <p className="student-history-empty">暂无作业记录</p> : <nav>{recent.map((item) => <button key={item.id} aria-current={activeId === item.id ? "page" : undefined} disabled={busy || exporting !== null} onClick={() => navigate(item.id)}><strong>{item.homework_topic}</strong><span>{item.meta.grade} · {item.meta.subject}</span><small><span className={`student-history-status ${item.status}`}>{LABELS[item.status]}</span>{new Date(item.created_at).toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" })}</small></button>)}</nav>}</aside>
    </div>}
  </div>;
}
