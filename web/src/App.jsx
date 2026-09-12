import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  BookOpenCheck,
  Check,
  ChevronLeft,
  ChevronRight,
  Download,
  Eye,
  ImagePlus,
  LoaderCircle,
  Plus,
  RefreshCw,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import UploadDialog from "./UploadDialog.jsx";
import { mathMarkup } from "./math.js";

const TIERS = {
  A: { title: "A 层", subtitle: "学有余力", tone: "violet" },
  B: { title: "B 层", subtitle: "中等水平", tone: "blue" },
  C: { title: "C 层", subtitle: "基础薄弱", tone: "orange" },
};

const STATUS_LABELS = {
  reviewing: "审核中",
  approved: "已通过审核",
  exported: "已导出",
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function apiError(response, fallback) {
  return response
    .json()
    .catch(() => ({}))
    .then((body) => {
      throw new Error(body.error || fallback);
    });
}

function questionText(question) {
  return question?.question_content || question?.question || "";
}

function normalizeQuestion(question) {
  return {
    ...question,
    question_type: question.question_type || "解答题",
    options: Array.isArray(question.options) ? question.options : [],
    difficulty: Number(question.difficulty || 3),
    approved: Boolean(question.approved),
  };
}

function getQuestions(report, tier) {
  return (report?.layered_homework?.[tier]?.questions || []).map(
    normalizeQuestion,
  );
}

function optionLabel(option, index) {
  return `${String.fromCharCode(65 + index)}. ${String(option).trim().replace(/^[A-D][.．、:：)]\s*/i, "")}`;
}

function questionMarkup(question, includeAnswers) {
  const options = question.question_type === "选择题" && Array.isArray(question.options)
    ? question.options.filter(Boolean)
    : [];
  return `<li class="export-question"><div class="export-kind">${esc(question.question_type || "题目")} · ${esc(question.knowledge_point || "综合")}</div><div class="export-content">${mathMarkup(questionText(question))}</div>${options.length ? `<ul class="export-options">${options.map((option, index) => `<li>${mathMarkup(optionLabel(option, index))}</li>`).join("")}</ul>` : ""}${question.illustration_url ? `<div class="export-illustration"><img src="${esc(question.illustration_url)}" alt="题目情境插图"></div>` : ""}${includeAnswers ? `<div class="export-answer"><b>答案：</b>${mathMarkup(question.answer || "未提供")}<br><b>解析：</b>${mathMarkup(question.analysis || "未提供")}</div>` : ""}</li>`;
}

function buildExportHtml(report, includeAnswers) {
  const info = report?.class_info || {};
  const title = info.class_name || "分层作业";
  const kind = includeAnswers
    ? "教师版 · 含答案与解析"
    : "学生版 · 不含答案与解析";
  const pending = Object.keys(TIERS).flatMap((tier) => getQuestions(report, tier)).filter((q) => !q.approved).length;
  const sections = Object.keys(TIERS)
    .map((tier) => {
      const questions = getQuestions(report, tier);
      if (!questions.length) return "";
      return `<section class="export-tier"><h2>${esc(TIERS[tier].title)} · ${esc(TIERS[tier].subtitle)} <span>${questions.length} 题</span></h2><ol>${questions.map((question) => questionMarkup(question, includeAnswers)).join("")}</ol></section>`;
    })
    .join("");
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)} · ${kind}</title><style>
    @page{margin:14mm}*{box-sizing:border-box}body{font-family:"Noto Sans SC","PingFang SC",Arial,sans-serif;max-width:780px;margin:30px auto;padding:0 20px;line-height:1.75;color:#17212b;background:#fff}h1{font-family:Georgia,"Noto Serif SC",serif;font-size:25px;border-bottom:2px solid #5b4bc4;padding-bottom:12px;margin:0 0 8px}h2{font-size:17px;color:#4b3aa8;border-bottom:1px solid #dce0ea;padding-bottom:7px;margin:30px 0 12px}h2 span{font-size:12px;color:#687580;font-weight:400;margin-left:7px}.export-meta{color:#687580;font-size:13px;margin:0 0 22px}.export-question{margin:0 0 18px;break-inside:avoid}.export-kind{font-size:12px;color:#687580;margin-bottom:2px}.export-content{font-size:14px;white-space:pre-wrap}.export-options{list-style:none;padding:0 0 0 17px;margin:5px 0;color:#4e5962;font-size:13px}.export-illustration{width:min(100%,240px);height:150px;margin:9px 0;display:flex;align-items:center;justify-content:flex-start;overflow:hidden;border:1px solid #e4e7ee;border-radius:8px;background:#fcfcfd}.export-illustration img{display:block;max-width:100%;max-height:100%;width:auto;height:auto;object-fit:contain}.export-answer{margin:8px 0;padding:8px 11px;background:#eef8f4;border-left:3px solid #4e9b84;font-size:13px}.export-tier{break-inside:auto}@media print{body{margin:0;max-width:none;padding:0}.export-illustration{max-width:58mm;height:35mm}.export-question{break-inside:avoid}}
    @page{size:A4;margin:14mm}body{font-family:"Noto Sans CJK SC","Noto Sans SC","PingFang SC",Arial,sans-serif;overflow-wrap:anywhere}h1{font-family:"Noto Serif CJK SC","Noto Serif SC","Songti SC",serif}h2{break-after:avoid}.export-question{orphans:3;widows:3}math{font-family:"STIX Two Math","STIX Math",math}
  </style></head><body><h1>${esc(title)}</h1><p class="export-meta">${esc(info.subject || "数学")} · ${esc(info.grade || "小学")} · ${esc(info.homework_topic || "本次作业")}<br>${kind}${pending ? `<br>审核草稿 · ${pending} 道题待审核` : ""}</p>${sections || "<p>暂无题目</p>"}</body></html>`;
}

async function downloadReport(caseId, report, includeAnswers) {
  const html = buildExportHtml(report, includeAnswers);
  const info = report?.class_info || {};
  const response = await fetch(`/api/cases/${encodeURIComponent(caseId)}/pdf`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ html, include_answers: includeAnswers }),
  });
  if (!response.ok) await apiError(response, "PDF 生成失败，请重试。");
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${info.class_name || "分层作业"}-${includeAnswers ? "教师版" : "学生版"}.pdf`;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function App() {
  const [cases, setCases] = useState([]);
  const [activeCase, setActiveCase] = useState(null);
  const [tier, setTier] = useState("A");
  const [questionIndex, setQuestionIndex] = useState(0);
  const [jobs, setJobs] = useState({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [exporting, setExporting] = useState(null);
  const [toast, setToast] = useState("");
  const [error, setError] = useState("");
  const [showStudentPreview, setShowStudentPreview] = useState(false);
  const [showUpload, setShowUpload] = useState(false);
  const [uploadJobId, setUploadJobId] = useState(null);
  const jobLocks = useRef(new Set());
  const exportLock = useRef(false);
  const caseDrafts = useRef(new Map());
  const loadSequence = useRef(0);
  if (activeCase) caseDrafts.current.set(activeCase.id, activeCase);

  const report = activeCase?.report || {};
  const questions = useMemo(() => getQuestions(report, tier), [report, tier]);
  const currentQuestion =
    questions[Math.min(questionIndex, Math.max(questions.length - 1, 0))];
  const allQuestions = useMemo(
    () => Object.keys(TIERS).flatMap((key) => getQuestions(report, key)),
    [report],
  );
  const pendingCount = allQuestions.filter(
    (question) => !question.approved,
  ).length;

  useEffect(() => {
    let cancelled = false;
    async function init() {
      try {
        const response = await fetch("/api/cases");
        if (!response.ok) await apiError(response, "案例列表读取失败");
        const data = await response.json();
        if (cancelled) return;
        setCases(data.cases || []);
        if (data.cases?.[0]) await loadCase(data.cases[0].id);
      } catch (cause) {
        if (!cancelled) setError(cause.message || "工作台加载失败");
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    init();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (questionIndex >= questions.length && questions.length)
      setQuestionIndex(questions.length - 1);
  }, [questionIndex, questions.length]);

  useEffect(() => {
    if (!toast) return undefined;
    const timer = setTimeout(() => setToast(""), 2800);
    return () => clearTimeout(timer);
  }, [toast]);

  async function loadCase(id) {
    const sequence = ++loadSequence.current;
    if (caseDrafts.current.has(id)) {
      setActiveCase(caseDrafts.current.get(id));
      setTier("A");
      setQuestionIndex(0);
      return;
    }
    const response = await fetch(`/api/cases/${encodeURIComponent(id)}`);
    if (!response.ok) await apiError(response, "案例读取失败");
    const data = await response.json();
    if (sequence !== loadSequence.current) return;
    setActiveCase(data);
    setTier("A");
    setQuestionIndex(0);
    setError("");
    return data;
  }

  async function createDemo(cancelled = false) {
    const sequence = ++loadSequence.current;
    const response = await fetch("/api/cases/demo", { method: "POST" });
    if (!response.ok) await apiError(response, "演示案例创建失败");
    const data = await response.json();
    setCases((items) => [data, ...items.filter((item) => item.id !== data.id)]);
    if (!cancelled && sequence === loadSequence.current) {
      setActiveCase(caseDrafts.current.get(data.id) || data);
      setTier("A");
      setQuestionIndex(0);
    }
  }

  function notify(message) {
    setToast(message);
  }

  async function saveCase(
    nextReport,
    status = activeCase?.status || "reviewing",
  ) {
    if (!activeCase) return;
    setSaving(true);
    try {
      const response = await fetch(
        `/api/cases/${encodeURIComponent(activeCase.id)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ report: nextReport, status }),
        },
      );
      if (!response.ok) await apiError(response, "保存失败");
      const data = await response.json();
      // A generation response may arrive after the save snapshot was sent.
      // Retain those newer image changes when reconciling the save response.
      const cached = caseDrafts.current.get(data.id);
      for (const [key, layer] of Object.entries(data.report.layered_homework || {})) {
        layer.questions.forEach((question, index) => {
          const latest = cached?.report.layered_homework?.[key]?.questions[index];
          const submitted = nextReport.layered_homework?.[key]?.questions[index];
          if (latest && latest.illustration_url !== submitted?.illustration_url) {
            if (latest.illustration_url) question.illustration_url = latest.illustration_url;
            else delete question.illustration_url;
            question.approved = false;
            data.status = "reviewing";
          }
        });
      }
      caseDrafts.current.set(data.id, data);
      setActiveCase((current) => (current?.id === data.id ? data : current));
      setCases((items) =>
        items.map((item) => (item.id === data.id ? data : item)),
      );
      return data;
    } finally {
      setSaving(false);
    }
  }

  function updateQuestion(patch) {
    const nextReport = structuredClone(report);
    const nextQuestions = nextReport.layered_homework?.[tier]?.questions || [];
    nextQuestions[questionIndex] = {
      ...nextQuestions[questionIndex],
      ...patch,
    };
    return nextReport;
  }

  function editQuestion(patch) {
    setActiveCase({
      ...activeCase,
      status: "reviewing",
      report: updateQuestion({
        ...patch,
        approved: false,
        teacher_edited: true,
      }),
    });
  }

  async function toggleApproval() {
    if (!currentQuestion) return;
    try {
      const nextReport = updateQuestion({
        approved: !currentQuestion.approved,
        teacher_edited: true,
      });
      const approved = Object.keys(TIERS).flatMap((key) => getQuestions(nextReport, key)).every((q) => q.approved);
      await saveCase(nextReport, approved ? "approved" : "reviewing");
      notify(currentQuestion.approved ? "已恢复为待审核" : "题目已通过审核");
    } catch (cause) {
      notify(cause.message || "保存失败");
    }
  }

  async function approveAll() {
    const nextReport = structuredClone(report);
    Object.values(nextReport.layered_homework || {}).forEach((layer) => {
      (layer.questions || []).forEach((question) => {
        question.approved = true;
        question.teacher_edited = true;
      });
    });
    try {
      await saveCase(nextReport, "approved");
      notify("全部题目已通过审核");
    } catch (cause) {
      notify(cause.message || "保存失败");
    }
  }

  async function generateIllustration() {
    if (!activeCase || !currentQuestion) return;
    const caseId = activeCase.id;
    const targetTier = tier;
    const targetIndex = questionIndex;
    const key = `${caseId}:${targetTier}:${targetIndex}`;
    if (jobLocks.current.has(key)) return;
    jobLocks.current.add(key);
    setJobs((items) => ({ ...items, [key]: "pending" }));
    try {
      await saveCase(report, "reviewing");
      const response = await fetch(
        `/api/cases/${encodeURIComponent(caseId)}/questions/${targetTier}/${targetIndex}/illustration`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        },
      );
      if (!response.ok) await apiError(response, "图片生成失败，请稍后重试");
      const data = await response.json();
      const cached = caseDrafts.current.get(caseId);
      if (cached) {
        const nextReport = structuredClone(cached.report);
        const target =
          nextReport.layered_homework?.[targetTier]?.questions?.[targetIndex];
        if (target)
          Object.assign(target, {
            illustration_url: data.illustration_url,
            approved: false,
          });
        caseDrafts.current.set(caseId, {
          ...cached,
          report: nextReport,
          status: "reviewing",
        });
      }
      setActiveCase((current) => {
        if (current?.id !== caseId) return current;
        const nextReport = structuredClone(current.report);
        const target =
          nextReport.layered_homework?.[targetTier]?.questions?.[targetIndex];
        if (target)
          Object.assign(target, {
            illustration_url: data.illustration_url,
            approved: false,
          });
        return { ...current, report: nextReport, status: "reviewing" };
      });
      setCases((items) =>
        items.map((item) =>
          item.id === caseId ? { ...item, status: "reviewing" } : item,
        ),
      );
      setJobs((items) => ({ ...items, [key]: "done" }));
      notify("情境插图已生成并保存");
    } catch (cause) {
      setJobs((items) => ({ ...items, [key]: "error" }));
      notify(cause.message || "图片生成失败，请稍后重试");
    } finally {
      jobLocks.current.delete(key);
    }
  }

  async function removeIllustration() {
    const caseId = activeCase.id;
    const targetTier = tier;
    const targetIndex = questionIndex;
    setSaving(true);
    try {
      const response = await fetch(
        `/api/cases/${encodeURIComponent(caseId)}/questions/${targetTier}/${targetIndex}/illustration`,
        { method: "DELETE" },
      );
      if (!response.ok) await apiError(response, "移除插图失败");
      const cached = caseDrafts.current.get(caseId);
      if (cached) {
        const nextReport = structuredClone(cached.report);
        const target =
          nextReport.layered_homework[targetTier].questions[targetIndex];
        delete target.illustration_url;
        target.approved = false;
        const next = { ...cached, report: nextReport, status: "reviewing" };
        caseDrafts.current.set(caseId, next);
        setActiveCase((current) => (current?.id === caseId ? next : current));
      }
      setJobs((items) => {
        const next = { ...items };
        delete next[`${caseId}:${targetTier}:${targetIndex}`];
        return next;
      });
      setCases((items) =>
        items.map((item) =>
          item.id === caseId ? { ...item, status: "reviewing" } : item,
        ),
      );
      notify("已移除情境插图");
    } catch (cause) {
      notify(cause.message || "保存失败");
    } finally {
      setSaving(false);
    }
  }

  function changeTier(nextTier) {
    setTier(nextTier);
    setQuestionIndex(0);
  }

  function changeQuestion(nextIndex) {
    if (!questions.length) return;
    setQuestionIndex((nextIndex + questions.length) % questions.length);
  }

  async function exportFile(includeAnswers) {
    if (!activeCase || saving || exportLock.current) return;
    exportLock.current = true;
    setExporting(includeAnswers ? "teacher" : "student");
    try {
      await downloadReport(activeCase.id, report, includeAnswers);
      notify(pendingCount ? `已下载 PDF 审核草稿，仍有 ${pendingCount} 道题待审核` : `已下载完整 A/B/C ${includeAnswers ? "教师版" : "学生版"} PDF`);
      // Only mark the exported snapshot; edits made during rendering stay pending.
      if (includeAnswers && !pendingCount && activeCase.status !== "exported"
        && caseDrafts.current.get(activeCase.id)?.report === report) {
        await saveCase(report, "exported").catch(() => notify("PDF 已下载，但状态更新失败"));
      }
    } catch (cause) {
      notify(cause instanceof TypeError ? "连接中断，请重试下载 PDF。" : cause.message);
    } finally {
      exportLock.current = false;
      setExporting(null);
    }
  }

  if (loading)
    return (
      <div className="loading-screen">
        <div className="loader" />
        <span>正在打开教师工作台</span>
      </div>
    );

  const info = report.class_info || {};
  const overview = report.overall_data_overview || {};
  const weakPoints = report.weak_knowledge_points_ranking || [];
  const jobKey = activeCase ? `${activeCase.id}:${tier}:${questionIndex}` : "";
  const illustrationState = jobs[jobKey];

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <BookOpenCheck size={20} />
          </div>
          <div>
            <strong>错题分层作业</strong>
            <small>教师审核工作台</small>
          </div>
        </div>
        <div className="top-actions">
          <span className="live-badge">
            {activeCase?.source_mode === "live"
              ? "实时分析"
              : activeCase?.source_mode === "demo_fallback"
                ? "演示数据 · 实时分析未完成"
                : "演示案例"}
          </span>
          <button
            className="top-action"
            onClick={() => createDemo().catch((cause) => notify(cause.message))}
          >
            <RefreshCw size={14} />
            载入演示案例
          </button>
          <button className="primary" onClick={() => setShowUpload(true)}>
            <Upload size={14} />
            上传作业
          </button>
        </div>
      </header>
      <aside className="sidebar">
        <div className="side-label">案例库 / CASES</div>
        <button className="new-case" onClick={() => setShowUpload(true)}>
          <Plus size={14} />
          新建分析案例
        </button>
        <div className="case-list">
          {cases.length ? (
            cases.map((item) => (
              <button
                key={item.id}
                className={`case-item ${activeCase?.id === item.id ? "active" : ""}`}
                onClick={() =>
                  loadCase(item.id).catch((cause) => notify(cause.message))
                }
              >
                <strong>
                  {item.class_name} · {item.subject}
                </strong>
                <span>
                  {item.homework_topic} ·{" "}
                  {STATUS_LABELS[item.status] || "审核中"}
                </span>
              </button>
            ))
          ) : (
            <div className="empty">暂无案例</div>
          )}
        </div>
        <div className="side-foot">
          <b>教师工作区</b>
          <br />
          {cases.length} 个分析案例
        </div>
      </aside>
      <main className="main-content">
        <div className="page-head">
          <div>
            <div className="eyebrow">CLASSROOM INTELLIGENCE / 01</div>
            <h1>
              {report.report_title || `${info.class_name || "班级"} · 学情分析`}
            </h1>
            <p>
              {info.subject || "数学"} · {info.grade || "小学"} ·{" "}
              {info.homework_topic || "本次作业"}{" "}
              <span
                className={`status-pill ${activeCase?.status === "reviewing" ? "pending" : "approved"}`}
              >
                {STATUS_LABELS[activeCase?.status] || "审核中"}
              </span>
            </p>
          </div>
          <div className="head-buttons">
            <button
              className="secondary"
              onClick={() => setShowStudentPreview(true)}
            >
              <Eye size={14} />
              学生视图
            </button>
            <button
              className="secondary"
              disabled={saving || Boolean(exporting) || !activeCase}
              onClick={() => exportFile(false)}
            >
              {exporting === "student" ? <LoaderCircle className="spin" size={14} /> : <Download size={14} />}
              {exporting === "student" ? "正在生成 PDF" : "学生版 PDF"}
            </button>
            <button
              className="secondary"
              disabled={saving || Boolean(exporting) || !activeCase}
              onClick={() => exportFile(true)}
            >
              {exporting === "teacher" ? <LoaderCircle className="spin" size={14} /> : <Download size={14} />}
              {exporting === "teacher" ? "正在生成 PDF" : "教师版 PDF"}
            </button>
            <button
              className="primary"
              disabled={saving || !pendingCount}
              onClick={approveAll}
            >
              <Check size={14} />
              {pendingCount ? `通过全部 · ${pendingCount}` : "全部已通过"}
            </button>
          </div>
        </div>
        {error && <div className="error-banner">{error}</div>}
        <div className="flow">
          <span className="done">01 上传作业</span>
          <i>›</i>
          <span className="done">02 AI 分析</span>
          <i>›</i>
          <span className="current">03 教师审核</span>
          <i>›</i>
          <span className={activeCase?.status === "exported" ? "done" : ""}>
            04 导出材料
          </span>
        </div>
        <section className="metrics">
          <Metric
            label="作业份数"
            value={overview.total_students ?? "—"}
            hint={report.batch_summary ? "纳入统计的有效作业" : "按上传作业份数统计"}
          />
          <Metric
            label="班级正确率"
            value={
              overview.accuracy_rate == null
                ? "—"
                : `${Math.round(Number(overview.accuracy_rate) * 100)}%`
            }
            hint="识别后的整体表现"
            tone="good"
          />
          <Metric
            label="待审核题目"
            value={pendingCount}
            hint="逐层检查后再交付"
            tone="attention"
          />
          <Metric
            label="高频薄弱点"
            value={weakPoints.length || "—"}
            hint="用于安排本次干预"
            tone="focus"
          />
        </section>
        {report.batch_summary && <div className="batch-provenance">
          <span>提交 {report.batch_summary.submitted_count} 份 · 有效 {report.batch_summary.valid_count} 份 · 未纳入统计 {report.batch_summary.submitted_count - report.batch_summary.valid_count} 份</span>
          {report.batch_job_id && <button className="text-button" onClick={() => { setUploadJobId(report.batch_job_id); setShowUpload(true); }}>查看处理记录<ChevronRight size={14} /></button>}
        </div>}
        <div className="workspace">
          <div className="left-column">
            <section className="panel">
              <div className="panel-head">
                <div>
                  <h2>班级学情 · 错因证据</h2>
                  <p>AI 从作业中归纳出的共性问题，作为分层依据</p>
                </div>
                <span className="mini-status">已完成分析</span>
              </div>
              <div className="panel-body">
                {!weakPoints.length && <div className="empty">暂无可用的错因证据</div>}
                <div className="insight-grid">
                  {weakPoints.slice(0, 4).map((item, index) => (
                    <div
                      className="insight"
                      key={`${item.knowledge_point}-${index}`}
                    >
                      <span>
                        {item.error_rate == null
                          ? "薄弱点"
                          : `错误率 ${Math.round(Number(item.error_rate) * 100)}%`}
                      </span>
                      <h3>{item.knowledge_point}</h3>
                      <p>
                        {(item.typical_errors || []).join("；") ||
                          item.common_error_type ||
                          "需要在本次作业中重点关注。"}
                      </p>
                    </div>
                  ))}
                </div>
                {weakPoints.length > 0 && (
                  <div className="bars">
                    {weakPoints.slice(0, 3).map((item, index) => (
                      <div
                        className="bar-row"
                        key={`${item.knowledge_point}-bar`}
                      >
                        <label>{item.knowledge_point}</label>
                        <div className="bar-track">
                          <span
                            className={`bar-fill bar-${index}`}
                            style={{
                              width: `${Math.min(100, Math.max(0, Number(item.error_rate || 0) * 100))}%`,
                            }}
                          />
                        </div>
                        <b>
                          {item.error_rate == null
                            ? "—"
                            : `${Math.round(Number(item.error_rate) * 100)}%`}
                        </b>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </section>
            {report.teaching_suggestions?.length > 0 && (
              <section className="panel teaching-suggestions">
                <div className="panel-head"><h2>教学建议</h2></div>
                <ol>{report.teaching_suggestions.map((suggestion, index) => <li key={index}>{suggestion}</li>)}</ol>
              </section>
            )}
            <section className="panel review-panel">
              <div className="panel-head">
                <div>
                  <h2>分层作业审核</h2>
                  <p>
                    {allQuestions.length} 道题 ·{" "}
                    {allQuestions.length - pendingCount} 道已审 · {pendingCount}{" "}
                    道待审
                  </p>
                </div>
                <span className={`mini-status ${pendingCount ? "warn" : "ok"}`}>
                  {pendingCount ? `${pendingCount} 题待审` : "全部已通过"}
                </span>
              </div>
              <div className="panel-body">
                <div className="tier-tabs">
                  {Object.keys(TIERS).map((key) => {
                    const tierQuestions = getQuestions(report, key);
                    const approved = tierQuestions.filter(
                      (question) => question.approved,
                    ).length;
                    return (
                      <button
                        key={key}
                        className={`tier-tab ${tier === key ? "active" : ""}`}
                        onClick={() => changeTier(key)}
                      >
                        <span className={`tier-dot ${TIERS[key].tone}`} />
                        <span>{TIERS[key].title}</span>
                        <small>{TIERS[key].subtitle}</small>
                        <em>
                          {tierQuestions.length - approved
                            ? `${tierQuestions.length - approved} 待审`
                            : "全部已审"}
                        </em>
                      </button>
                    );
                  })}
                </div>
                <nav className="question-picker" aria-label={`${tier} 层题目`}>
                  {questions.map((question, index) => (
                    <button
                      key={index}
                      aria-current={
                        questionIndex === index ? "true" : undefined
                      }
                      className={`${questionIndex === index ? "selected" : ""} ${question.approved ? "approved" : "pending"}`}
                      onClick={() => setQuestionIndex(index)}
                    >
                      <span>第 {index + 1} 题</span>
                      <small>{question.approved ? "已通过" : "待审核"}</small>
                      {jobs[`${activeCase?.id}:${tier}:${index}`] ===
                        "pending" && (
                        <LoaderCircle className="spin" size={12} />
                      )}
                    </button>
                  ))}
                </nav>
                {currentQuestion ? (
                  <QuestionEditor
                    question={currentQuestion}
                    index={questionIndex}
                    total={questions.length}
                    illustrationState={illustrationState}
                    saving={saving}
                    onChange={editQuestion}
                    onToggleApproval={toggleApproval}
                    onGenerateIllustration={generateIllustration}
                    onRemoveIllustration={removeIllustration}
                    onNavigate={changeQuestion}
                  />
                ) : (
                  <div className="empty large">该层暂时没有题目</div>
                )}
              </div>
            </section>
          </div>
          <aside className="right-column">
            <section className="panel">
              <div className="panel-head">
                <div>
                  <h2>审核清单</h2>
                  <p>让 AI 建议经过教师确认</p>
                </div>
                <span className="mini-status warn">
                  {pendingCount ? `${pendingCount} 待审` : "已完成"}
                </span>
              </div>
              <div className="panel-body review-list">
                {Object.keys(TIERS).map((key) => {
                  const list = getQuestions(report, key);
                  const approved = list.filter(
                    (question) => question.approved,
                  ).length;
                  return (
                    <button
                      key={key}
                      className={`review-row ${tier === key ? "selected" : ""}`}
                      onClick={() => changeTier(key)}
                    >
                      <span
                        className={`review-dot ${list.length && approved === list.length ? "done" : ""}`}
                      />
                      <span>
                        <b>
                          {TIERS[key].title} · {TIERS[key].subtitle}
                        </b>
                        <small>
                          {list.length} 道题 · {approved} 道已审核 ·{" "}
                          {list.length - approved} 道待审
                        </small>
                      </span>
                      <strong>
                        {approved}/{list.length}
                      </strong>
                    </button>
                  );
                })}
              </div>
              <div className="preview-block">
                <div className="preview-title">
                  <h3>学生版预览</h3>
                  <button
                    className="text-button"
                    onClick={() => setShowStudentPreview(true)}
                  >
                    查看全部
                  </button>
                </div>
                <div className="preview-sheet">
                  <Preview report={report} includeAnswers={false} />
                </div>
              </div>
            </section>
          </aside>
        </div>
      </main>
      {showStudentPreview && (
        <PreviewModal
          report={report}
          onClose={() => setShowStudentPreview(false)}
          onExport={exportFile}
          exporting={exporting}
          saving={saving}
        />
      )}
      {showUpload && (
        <UploadDialog
          initialJobId={uploadJobId}
          onClose={() => { setShowUpload(false); setUploadJobId(null); }}
          onComplete={(data) => {
            setActiveCase(caseDrafts.current.get(data.id) || data);
            setCases((items) => [data, ...items.filter((item) => item.id !== data.id)]);
            setTier("A");
            setQuestionIndex(0);
            setShowUpload(false);
            setUploadJobId(null);
            notify(data.notice || "分析完成，请逐题审核");
          }}
        />
      )}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}

function Metric({ label, value, hint, tone = "" }) {
  return (
    <div className={`metric ${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      <small>{hint}</small>
    </div>
  );
}

function QuestionEditor({
  question,
  index,
  total,
  illustrationState,
  saving,
  onChange,
  onToggleApproval,
  onGenerateIllustration,
  onRemoveIllustration,
  onNavigate,
}) {
  const draft = question;
  function patch(key, value) {
    onChange({ [key]: value });
  }
  function patchOption(index, value) {
    const options = [...(draft.options || [])];
    options[index] = value;
    patch("options", options);
  }
  return (
    <article className="question-card">
      <div className="question-meta">
        <span>
          QUESTION {String(index + 1).padStart(2, "0")} /{" "}
          {String(total).padStart(2, "0")}
        </span>
        <div className="question-nav">
          {total > 1 && (
            <>
              <button onClick={() => onNavigate(index - 1)} aria-label="上一题">
                <ChevronLeft size={16} />
              </button>
              <button onClick={() => onNavigate(index + 1)} aria-label="下一题">
                <ChevronRight size={16} />
              </button>
            </>
          )}
          <span className={question.approved ? "approved" : "pending"}>
            {question.approved ? "已通过" : "待审核"}
          </span>
        </div>
      </div>
      <fieldset className="question-form" disabled={saving}>
        <div className="field-grid">
          <label>
            题型
            <select
              value={draft.question_type}
              onChange={(event) =>
                onChange({
                  question_type: event.target.value,
                  options:
                    event.target.value === "选择题" ? ["", "", "", ""] : [],
                })
              }
            >
              <option>选择题</option>
              <option>填空题</option>
              <option>解答题</option>
            </select>
          </label>
          <label>
            知识点
            <input
              value={draft.knowledge_point || ""}
              onChange={(event) => patch("knowledge_point", event.target.value)}
            />
          </label>
          <label>
            难度
            <input
              type="number"
              min="1"
              max="5"
              value={draft.difficulty || 3}
              onChange={(event) =>
                patch("difficulty", Number(event.target.value || 3))
              }
            />
          </label>
        </div>
        <label className="field">
          题干
          <textarea
            value={questionText(draft)}
            onChange={(event) => patch("question_content", event.target.value)}
          />
        </label>
        {draft.question_type === "选择题" && (
          <div className="field">
            <span className="label">选项</span>
            <div className="options-grid">
              {[0, 1, 2, 3].map((optionIndex) => (
                <input
                  key={optionIndex}
                  aria-label={`选项 ${String.fromCharCode(65 + optionIndex)}`}
                  value={draft.options?.[optionIndex] || ""}
                  placeholder={`${String.fromCharCode(65 + optionIndex)}. 选项内容`}
                  onChange={(event) =>
                    patchOption(optionIndex, event.target.value)
                  }
                />
              ))}
            </div>
          </div>
        )}
        <div className="field">
          <span className="label">答案与解析</span>
          <input
            value={draft.answer || ""}
            aria-label="答案"
            placeholder="答案"
            onChange={(event) => patch("answer", event.target.value)}
          />
          <textarea
            value={draft.analysis || ""}
            aria-label="解析"
            placeholder="解析"
            onChange={(event) => patch("analysis", event.target.value)}
          />
        </div>
        {draft.illustration_url && (
          <div className="illustration-preview">
            <div className="label">情境插图</div>
            <div className="illustration-frame">
              <img src={draft.illustration_url} alt="题目情境插图" />
            </div>
            <button
              className="text-button danger"
              onClick={onRemoveIllustration}
              disabled={illustrationState === "pending"}
            >
              <Trash2 size={14} />
              移除插图
            </button>
          </div>
        )}
        <div className="question-actions">
          <div>
            <button
              className="secondary"
              onClick={onGenerateIllustration}
              disabled={illustrationState === "pending" || saving}
            >
              {illustrationState === "pending" ? (
                <LoaderCircle size={14} className="spin" />
              ) : (
                <ImagePlus size={14} />
              )}
              {illustrationState === "pending"
                ? "正在生成…"
                : draft.illustration_url
                  ? "重新生成插图"
                  : "生成情境插图"}
            </button>
            {illustrationState === "error" && (
              <small className="job-error">上次生成失败，可重试</small>
            )}
            {illustrationState === "done" && (
              <small className="job-done">已生成</small>
            )}
          </div>
          <button
            className={question.approved ? "secondary" : "primary"}
            onClick={onToggleApproval}
            disabled={saving}
          >
            <Check size={14} />
            {question.approved ? "退回待审核" : "保存并通过"}
          </button>
        </div>
      </fieldset>
    </article>
  );
}

function Preview({ report, includeAnswers }) {
  return (
    <div className="preview-content">
      {Object.keys(TIERS).map((key) => {
        const questions = getQuestions(report, key);
        if (!questions.length) return null;
        return (
          <section key={key}>
            <h4>
              {TIERS[key].title} · {TIERS[key].subtitle}{" "}
              <small>{questions.length} 题</small>
            </h4>
            <ol>
              {questions.map((question, index) => (
                <li key={`${key}-${index}`}>
                  <span className="question-type">
                    {question.question_type}
                  </span>
                  <div
                    className="math-content"
                    dangerouslySetInnerHTML={{
                      __html: mathMarkup(questionText(question)),
                    }}
                  />
                  {question.question_type === "选择题" && question.options?.filter(Boolean).length > 0 && (
                    <ul>
                      {question.options
                        .filter(Boolean)
                        .map((option, optionIndex) => (
                          <li
                            key={optionIndex}
                            dangerouslySetInnerHTML={{
                              __html: mathMarkup(optionLabel(option, optionIndex)),
                            }}
                          />
                        ))}
                    </ul>
                  )}
                  {question.illustration_url && (
                    <div className="illustration-frame preview-image">
                      <img src={question.illustration_url} alt="题目情境插图" />
                    </div>
                  )}
                  {includeAnswers && (
                    <div className="answer">
                      <b>答案：</b>
                      <span
                        dangerouslySetInnerHTML={{
                          __html: mathMarkup(question.answer || "未提供"),
                        }}
                      />
                      <br />
                      <b>解析：</b>
                      <span
                        dangerouslySetInnerHTML={{
                          __html: mathMarkup(question.analysis || "未提供"),
                        }}
                      />
                    </div>
                  )}
                </li>
              ))}
            </ol>
          </section>
        );
      })}
    </div>
  );
}

function PreviewModal({ report, onClose, onExport, exporting, saving }) {
  const dialog = useRef(null);
  const [includeAnswers, setIncludeAnswers] = useState(false);
  useEffect(() => {
    dialog.current.showModal();
  }, []);
  return (
    <dialog
      className="modal-card preview-dialog"
      ref={dialog}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <div className="modal-head">
        <div>
          <div className="eyebrow">STUDENT DELIVERY</div>
          <h2>{includeAnswers ? "教师版预览" : "学生版预览"}</h2>
          <div className="preview-mode" role="group" aria-label="预览版本">
            <button
              className={!includeAnswers ? "selected" : ""}
              onClick={() => setIncludeAnswers(false)}
            >
              学生版
            </button>
            <button
              className={includeAnswers ? "selected" : ""}
              onClick={() => setIncludeAnswers(true)}
            >
              教师版
            </button>
          </div>
        </div>
        <button className="close-button" onClick={onClose} aria-label="关闭">
          <X size={18} />
        </button>
      </div>
      <div className="modal-sheet">
        <Preview report={report} includeAnswers={includeAnswers} />
      </div>
      <div className="modal-actions">
        <button className="secondary" onClick={onClose}>
          返回工作台
        </button>
        <button className="primary" disabled={saving || Boolean(exporting)} onClick={() => onExport(includeAnswers)}>
          {exporting ? <LoaderCircle className="spin" size={14} /> : <Download size={14} />}
          {exporting ? "正在生成 PDF" : includeAnswers ? "下载教师版 PDF" : "下载学生版 PDF"}
        </button>
      </div>
    </dialog>
  );
}

export default App;
