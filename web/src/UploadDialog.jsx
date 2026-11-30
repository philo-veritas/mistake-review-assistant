import { useEffect, useRef, useState } from "react";
import { Check, FileImage, ImagePlus, LoaderCircle, PencilLine, Plus, RefreshCw, Trash2, Upload, X } from "lucide-react";
import { mathMarkup } from "./math.js";
import { compressedDataUrl, headerFooterStrip } from "./imageCompression.js";

const CURRENT_JOB_KEY = "homework-analysis-job-v1";
const ITEM_LABELS = {
  pending: "待分析", processing: "分析中", valid: "已完成",
  needs_review: "待核查", failed: "分析失败", excluded: "已排除",
};
const DEFAULT_META = { class_name: "", subject: "数学", grade: "六年级", homework_topic: "" };
// Percent inputs; the API takes fractions. A is inclusive, C exclusive.
// `mode` only matters with several pages: "unordered" probes header student
// IDs to find one complete set of pages for the question template.
const DEFAULT_OPTIONS = { pages: 1, a_min: 85, c_below: 60, mode: "unordered" };
const USABLE = ["pending", "failed", "needs_review"];
const MAX_FILES = 300;
const MAX_TOTAL_BYTES = 1500 * 1024 * 1024;
const MAX_BODY_BYTES = 10 * 1024 * 1024;

function templateRows(job) {
  return job.items.filter((item) => item.status !== "excluded").slice(0, job.pages_per_submission || 1);
}

function readyToFinalize(job) {
  const submissions = job.submission_counts;
  return job.items.every((item) => item.status === "valid") && submissions && submissions.valid === submissions.total;
}

function submissionLabel(submission, job) {
  if (submission.student_id) return `学号 ${submission.student_id}`;
  const index = job.items.findIndex((item) => item.id === submission.item_ids[0]);
  return `第 ${index + 1} 张图片`;
}
const ANSWER_LABELS = { correct: "正确", wrong: "错误", unanswered: "未作答", unreadable: "无法判断" };

function FactText({ children }) {
  return <span dangerouslySetInnerHTML={{ __html: mathMarkup(children) }} />;
}

function QuestionFacts({ questions, template }) {
  const [expanded, setExpanded] = useState(false);
  const counts = Object.fromEntries(Object.keys(ANSWER_LABELS).map((status) => [status, questions.filter((question) => question.status === status).length]));
  return <details className="batch-question-facts" onToggle={(event) => setExpanded(event.currentTarget.open)}>
    <summary>批改详情 · {questions.length} 题 · 错 {counts.wrong} · 未答 {counts.unanswered} · 未判 {counts.unreadable}</summary>
    {expanded && <ol>{questions.map((result) => {
      const question = template.questions.find((item) => item.id === result.question_id);
      return <li key={result.question_id}>
        <strong><FactText>{question?.stem || result.question_id}</FactText></strong>
        <FactText>{`${ANSWER_LABELS[result.status]} · 学生答案：${result.student_answer || "未识别到作答"}`}</FactText>
        <FactText>{`参考答案：${question?.reference_answer || "待确认"}`}</FactText>
        {result.error_reason && <FactText>{result.error_reason}</FactText>}
      </li>;
    })}</ol>}
  </details>;
}

function rememberedJob(value) {
  try {
    if (value === undefined) return localStorage.getItem(CURRENT_JOB_KEY);
    if (value) localStorage.setItem(CURRENT_JOB_KEY, value);
    else localStorage.removeItem(CURRENT_JOB_KEY);
  } catch { /* A disabled browser store must not prevent analysis. */ }
  return null;
}

async function request(path, method = "GET", body) {
  const response = await fetch(path, {
    method,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  const data = await response.json().catch(() => {
    throw new Error("服务暂时不可用，请稍后重试。");
  });
  if (!response.ok) throw new Error(data.detail || data.error || "请求失败，请稍后重试。");
  return data;
}

export default function UploadDialog({ onClose, onComplete, initialJobId = null }) {
  const [files, setFiles] = useState([]);
  const [job, setJob] = useState(null);
  const [restoring, setRestoring] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [progress, setProgress] = useState("");
  const [fileErrors, setFileErrors] = useState({});
  const [templateExpanded, setTemplateExpanded] = useState(false);
  const [meta, setMeta] = useState(DEFAULT_META);
  const [options, setOptions] = useState(DEFAULT_OPTIONS);
  const [editing, setEditing] = useState(null);
  const [picked, setPicked] = useState([]);
  const dialog = useRef(null);
  const fileInput = useRef(null);
  const folderInput = useRef(null);
  const replacementInput = useRef(null);
  const replacementId = useRef(null);
  const urls = useRef(new Set());
  const lock = useRef(false);
  const requestVersion = useRef(0);
  const remoteBusy = job?.status === "analyzing" || job?.status === "finalizing";
  const disabled = busy || restoring || remoteBusy;
  const completed = job?.status === "completed";

  useEffect(() => {
    dialog.current.showModal();
    let cancelled = false;
    const savedId = initialJobId || rememberedJob();
    async function restore() {
      try {
        if (savedId) {
          const saved = await request(`/api/analysis-jobs/${savedId}`);
          if (cancelled) return;
          applyJob(saved);
          setMeta(saved.meta);
          setOptions({
            pages: saved.pages_per_submission || 1,
            a_min: Math.round((saved.tier_rule?.A_min ?? 0.85) * 100),
            c_below: Math.round((saved.tier_rule?.C_below ?? 0.6) * 100),
            mode: saved.upload_mode || "ordered",
          });
        }
      } catch (cause) {
        if (!cancelled) setError(cause.message);
      } finally {
        if (!cancelled) setRestoring(false);
      }
    }
    restore();
    return () => {
      cancelled = true;
      urls.current.forEach((url) => URL.revokeObjectURL(url));
    };
  }, []);

  useEffect(() => {
    if (!job?.id || (!busy && !remoteBusy)) return;
    let cancelled = false;
    let timer;
    async function poll() {
      const version = requestVersion.current;
      try {
        const current = await request(`/api/analysis-jobs/${job.id}`);
        if (!cancelled && version === requestVersion.current) applyJob(current);
      } catch { /* The active request reports errors; polling is observational. */ }
      if (!cancelled) timer = setTimeout(poll, 1500);
    }
    timer = setTimeout(poll, 1500);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [job?.id, busy, remoteBusy]);

  function applyJob(current) {
    setJob(current);
    if (current.status !== "completed") rememberedJob(current.id);
    else if (rememberedJob() === current.id) rememberedJob(null);
    return current;
  }

  async function mutate(path, method, body) {
    requestVersion.current += 1;
    try {
      return applyJob(await request(path, method, body));
    } finally {
      requestVersion.current += 1;
    }
  }

  function selectFiles(incoming, replaceId = null) {
    if (disabled || lock.current || completed) return;
    const incomingFiles = Array.from(incoming);
    if (incomingFiles.some((file) => !["image/jpeg", "image/png", "image/webp"].includes(file.type)))
      return setError("仅支持 JPEG、PNG 和 WebP 图片。");
    if (incomingFiles.some((file) => file.size > 15 * 1024 * 1024))
      return setError("单张图片不能超过 15 MiB。");
    let attached;
    if (job) {
      const available = job.items.filter((item) => !["valid", "excluded", "processing"].includes(item.status));
      attached = incomingFiles.flatMap((file) => {
        const matching = replaceId
          ? available.filter((item) => item.id === replaceId)
          : available.filter((item) => item.name === file.name);
        if (matching.length !== 1 || (!replaceId && (
          incomingFiles.filter((item) => item.name === file.name).length !== 1 ||
          job.items.filter((item) => item.name === file.name).length !== 1
        ))) return [];
        return [{ file, id: matching[0].id }];
      });
      if (!attached.length) return setError("没有可匹配的待处理图片，请在对应作业右侧选择替换图片。");
    } else {
      const unique = new Set(files.map((item) => `${item.file.name}:${item.file.size}:${item.file.lastModified}`));
      attached = incomingFiles.flatMap((file) => {
        const key = `${file.name}:${file.size}:${file.lastModified}`;
        if (unique.has(key)) return [];
        unique.add(key);
        return [{ file }];
      });
    }
    const retained = files.filter((item) => !attached.some((next) => next.id && next.id === item.id));
    if (retained.length + attached.length > MAX_FILES) return setError(`一次最多分析 ${MAX_FILES} 张作业图片。`);
    if ([...retained, ...attached].reduce((sum, item) => sum + item.file.size, 0) > MAX_TOTAL_BYTES)
      return setError("图片总大小不能超过 1500 MiB。");
    files.filter((item) => !retained.includes(item)).forEach((item) => {
      URL.revokeObjectURL(item.preview);
      urls.current.delete(item.preview);
    });
    setFiles([...retained, ...attached.map((item) => {
      const preview = URL.createObjectURL(item.file);
      urls.current.add(preview);
      return { ...item, preview };
    })]);
    setFileErrors((errors) => Object.fromEntries(Object.entries(errors).filter(([id]) => !attached.some((item) => item.id === id))));
    setError(job && attached.length < incomingFiles.length ? "部分文件未匹配，请在对应作业右侧单独替换图片。" : "");
  }

  async function run(action) {
    if (lock.current || disabled) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (cause) {
      setError(cause instanceof TypeError ? "连接中断，请确认网络后重试。" : cause.message);
    } finally {
      lock.current = false;
      setBusy(false);
      setProgress("");
    }
  }

  // `together` keeps the template pages in one request; the server builds the
  // question template only from all N pages at once.
  async function sendBatch(current, rows, selectedFiles, { together = false } = {}) {
    const items = [];
    for (const row of rows) {
      const file = selectedFiles.find((item) => item.id === row.id);
      if (!file) continue;
      setProgress(`正在处理 ${row.name}`);
      try {
        const url = await compressedDataUrl(file, current.items.length > 1);
        if (new Blob([JSON.stringify({ items: [{ id: row.id, url, name: file.file.name }] })]).size > MAX_BODY_BYTES)
          throw new Error("压缩后仍超过 10 MiB，请替换较小的图片。");
        items.push({ id: row.id, url, name: file.file.name });
        setFileErrors((errors) => { const next = { ...errors }; delete next[row.id]; return next; });
      } catch (cause) {
        setFileErrors((errors) => ({ ...errors, [row.id]: cause.message }));
      }
    }
    if (!items.length || (together && items.length !== rows.length)) return current;
    // Bound each request by serialized size as well as image count.
    const groups = [];
    let group = [];
    for (const item of items) {
      if (group.length && new Blob([JSON.stringify({ items: [...group, item] })]).size > MAX_BODY_BYTES) {
        groups.push(group);
        group = [];
      }
      group.push(item);
    }
    if (group.length) groups.push(group);
    if (together && groups.length > 1) {
      setError(`前 ${rows.length} 张图片压缩后超过 10 MiB，请替换较小的图片。`);
      return current;
    }
    const pages = current.pages_per_submission || 1;
    for (const entries of groups) {
      setProgress(current.template
        ? `正在核对与批改 ${entries.length} ${pages > 1 ? "页" : "份作业"}`
        : pages > 1 ? `正在提取 ${pages} 页题目并批改` : "正在提取题目并分析第一份作业");
      try {
        current = await mutate(`/api/analysis-jobs/${current.id}/batch`, "POST", { items: entries });
      } catch (cause) {
        setError(cause instanceof TypeError ? "部分请求连接中断，可在下方重试。" : cause.message);
        current = applyJob(await request(`/api/analysis-jobs/${current.id}`));
        if (current.status === "analyzing") break;
      }
    }
    return current;
  }

  async function openReport(current) {
    onComplete(await request(`/api/cases/${current.case_id}`));
  }

  async function finalize(current) {
    setProgress("正在汇总有效作业并生成分层练习…");
    const result = await mutate(`/api/analysis-jobs/${current.id}/finalize`, "POST");
    if (result.status === "completed") await openReport(result);
  }

  // Reads header strips in upload order until one complete set of pages is
  // known; the server decides which probed images form a candidate set.
  async function probeForTemplate(current, selectedFiles) {
    const hasFile = (id) => selectedFiles.some((item) => item.id === id);
    const ready = (state) => (state.template_candidates || []).find((ids) => ids.every(hasFile));
    const skipped = new Set();
    let found = ready(current);
    while (!found) {
      const queue = current.items.filter((item) => USABLE.includes(item.status) && !item.probe
        && !skipped.has(item.id) && hasFile(item.id)).slice(0, 6);
      if (!queue.length) break;
      const usable = current.items.filter((item) => item.status !== "excluded").length;
      const probed = current.items.filter((item) => item.probe && item.status !== "excluded").length;
      setProgress(`正在识别页眉学号以选取题目模板（已识别 ${probed} / ${usable} 张）`);
      const items = [];
      for (const row of queue) {
        try {
          items.push({ id: row.id, url: await headerFooterStrip(selectedFiles.find((item) => item.id === row.id)) });
        } catch (cause) {
          skipped.add(row.id);
          setFileErrors((errors) => ({ ...errors, [row.id]: cause.message }));
        }
      }
      if (!items.length) continue;
      current = await mutate(`/api/analysis-jobs/${current.id}/probe`, "POST", { items });
      found = ready(current);
    }
    return [current, found ? found.map((id) => current.items.find((item) => item.id === id)) : null];
  }

  async function buildTemplate(current, selectedFiles) {
    const pages = current.pages_per_submission || 1;
    const hasFile = (id) => selectedFiles.some((item) => item.id === id);
    const chosen = current.items.filter((item) => picked.includes(item.id) && USABLE.includes(item.status));
    const manual = chosen.length === pages;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      let rows;
      if (manual) rows = chosen;
      else if (current.upload_mode === "unordered") {
        [current, rows] = await probeForTemplate(current, selectedFiles);
        if (!rows) {
          setError(`未能自动找到同一名学生的全部 ${pages} 页。请在列表中勾选 ${pages} 张覆盖第 1 至 ${pages} 页的图片用作模板，再点击“用所选图片建立模板”。`);
          return current;
        }
      } else {
        rows = templateRows(current);
        if (rows.length < pages || rows.some((row) => !hasFile(row.id))) {
          setError(pages > 1
            ? `请重新选择前 ${pages} 张图片，或勾选 ${pages} 张图片用作模板。`
            : "请重新选择第一份作业图片，或排除后使用下一份建立题目模板。");
          return current;
        }
      }
      if (rows.some((row) => !hasFile(row.id))) {
        setError("请先重新选择所勾选模板图片的原图。");
        return current;
      }
      const attempts = (current.template_attempts || []).length;
      current = await sendBatch(current, rows, selectedFiles, { together: true });
      if (current.template) {
        setPicked([]);
        return current;
      }
      // Unordered mode moves on to the next complete student only when this
      // set itself could not form a template, not on transport failures.
      if (manual || current.upload_mode !== "unordered" || (current.template_attempts || []).length === attempts) {
        const reason = manual ? "所选图片未能建立题目模板，请换一组覆盖全部页面的图片。"
          : rows.map((row) => current.items.find((item) => item.id === row.id)?.reason).find(Boolean);
        setError(reason || "题目模板尚未建立，请重试、替换或排除模板图片。");
        return current;
      }
    }
    setError(`连续 3 组图片未能建立题目模板，请检查图片是否清晰，或勾选 ${pages} 张图片手动指定模板。`);
    return current;
  }

  async function continueAnalysis(current, selectedFiles = files) {
    if (!current.template) {
      current = await buildTemplate(current, selectedFiles);
      if (!current.template) return;
    }
    const remaining = current.items.filter((item) => item.status === "pending" && selectedFiles.some((file) => file.id === item.id));
    for (let index = 0; index < remaining.length; index += 4) {
      current = await sendBatch(current, remaining.slice(index, index + 4), selectedFiles);
      if (current.status === "analyzing") return;
    }
    if (readyToFinalize(current)) await finalize(current);
  }

  async function submit(event) {
    event.preventDefault();
    if (job) return run(() => completed ? openReport(job) : continueAnalysis(job));
    if (!files.length) return setError("请先选择作业图片。");
    const context = Object.fromEntries(Object.entries(meta).map(([key, value]) => [key, value.trim()]));
    if (Object.entries(context).some(([key, value]) => key !== "homework_topic" && !value))
      return setError("请填写完整的班级与作业信息。");
    const aMin = Number(options.a_min);
    const cBelow = Number(options.c_below);
    if (!(cBelow > 0 && cBelow <= aMin && aMin <= 100)) return setError("分层阈值需满足 0 < C 层上限 ≤ A 层下限 ≤ 100。");
    if (files.length < options.pages) return setError(`每份 ${options.pages} 页，至少需要选择 ${options.pages} 张图片。`);
    await run(async () => {
      const created = await mutate("/api/analysis-jobs", "POST", {
        meta: context,
        files: files.map((item) => ({ name: item.file.name })),
        pages_per_submission: options.pages,
        upload_mode: options.pages > 1 ? options.mode : "ordered",
        tier_rule: { A_min: aMin / 100, C_below: cBelow / 100 },
      });
      const selectedFiles = files.map((item, index) => ({ ...item, id: created.items[index].id }));
      setFiles(selectedFiles);
      await continueAnalysis(created, selectedFiles);
    });
  }

  function newAnalysis() {
    urls.current.forEach((url) => URL.revokeObjectURL(url));
    urls.current.clear();
    setFiles([]);
    setFileErrors({});
    setEditing(null);
    setPicked([]);
    setTemplateExpanded(false);
    requestVersion.current += 1;
    setJob(null);
    rememberedJob(null);
    setError("");
    setProgress("");
  }

  async function retry(row) {
    await run(async () => {
      if (!job.template) return continueAnalysis(job);
      const current = await sendBatch(job, [row], files);
      await continueAnalysis(current);
    });
  }

  async function retryFailed() {
    await run(async () => {
      let current = job;
      const remaining = retryableFailures;
      const missing = failedRows.length - remaining.length;
      if (missing) setError(`本次重试 ${remaining.length} 份，另有 ${missing} 份失败作业需要重新选择原图。`);
      if (!current.template) return continueAnalysis(current);
      for (let index = 0; index < remaining.length; index += 4) {
        current = await sendBatch(current, remaining.slice(index, index + 4), files);
        if (current.status === "analyzing") return;
      }
      if (readyToFinalize(current)) await finalize(current);
    });
  }

  async function exclude(row) {
    setPicked((current) => current.filter((id) => id !== row.id));
    await run(() => mutate(`/api/analysis-jobs/${job.id}/items/${row.id}`, "PATCH", { action: "exclude" }));
  }

  async function assignStudent() {
    const { id, value } = editing;
    await run(async () => {
      await mutate(`/api/analysis-jobs/${job.id}/items/${id}`, "PATCH", { action: "assign_student", student_id: value.trim() });
      setEditing(null);
    });
  }

  const rows = job ? job.items : files.map((item) => ({ name: item.file.name, preview: item.preview }));
  const counts = job?.counts;
  const pages = job ? job.pages_per_submission || 1 : options.pages;
  const submissionCounts = job?.submission_counts;
  const submissionOf = new Map((job?.submissions || []).flatMap((submission) => submission.item_ids.map((id) => [id, submission])));
  const reviewSubmissions = (job?.submissions || []).filter((submission) => submission.status === "needs_review"
    && (pages > 1 || submission.item_ids.length > 1));
  const finishedCount = counts ? counts.valid + counts.needs_review + counts.failed + counts.excluded : 0;
  const canFinalize = submissionCounts?.valid > 0 && !counts.pending && !counts.processing && !completed;
  const missingFiles = job?.items.filter((item) => ["pending", "failed", "needs_review"].includes(item.status) && !files.some((file) => file.id === item.id)).length || 0;
  const templateItemIds = !job || job.template ? [] : picked.length ? picked
    : job.upload_mode === "ordered" ? templateRows(job).map((item) => item.id) : [];
  const pickable = Boolean(job && !job.template && !completed && !disabled);
  const manualTemplate = Boolean(job && !job.template && !completed) && picked.length === pages;
  const failedRows = job?.items.filter((item) => item.status === "failed") || [];
  const retryableFailures = failedRows.filter((item) => files.some((file) => file.id === item.id)
    && (job.template || job.upload_mode === "unordered" || templateItemIds.includes(item.id)));
  const unit = pages > 1 ? "页" : "份";

  return (
    <dialog className="upload-dialog" ref={dialog}
      onCancel={(event) => {
        if (event.target !== dialog.current) return;
        event.preventDefault();
        if (!disabled) onClose();
      }}
      onPaste={(event) => {
        const images = Array.from(event.clipboardData.files).filter((file) => file.type.startsWith("image/"));
        if (images.length) { event.preventDefault(); selectFiles(images); }
      }}
    >
      <div className="modal-head">
        <div><div className="eyebrow">HOMEWORK ANALYSIS</div><h2>{job ? "作业分析进度" : "新建作业分析"}</h2></div>
        <button className="close-button" title="关闭" aria-label="关闭" disabled={disabled} onClick={onClose}><X size={18} /></button>
      </div>
      <form onSubmit={submit}>
        {job ? <div className="batch-meta"><strong>{meta.class_name}</strong><span>{meta.grade} · {meta.subject}</span></div> : <fieldset disabled={disabled} className="upload-fields">
          <div className="upload-context">
            {[["class_name", "班级"], ["grade", "年级"], ["homework_topic", "作业主题（选填）"]].map(([key, label]) => (
              <label className={key === "homework_topic" ? "wide field" : "field"} key={key}>
                {label}
                {key === "grade" ? (
                  <select required value={meta.grade} onChange={(event) => setMeta((current) => ({ ...current, grade: event.target.value }))}>
                    {[["小学", ["一年级", "二年级", "三年级", "四年级", "五年级", "六年级"]], ["初中", ["初一", "初二", "初三"]], ["高中", ["高一", "高二", "高三"]]].map(([stage, grades]) => (
                      <optgroup key={stage} label={stage}>{grades.map((grade) => <option key={grade} value={grade}>{grade}</option>)}</optgroup>
                    ))}
                  </select>
                ) : (
                  <input required={key !== "homework_topic"} maxLength={240} value={meta[key]}
                    onChange={(event) => setMeta((current) => ({ ...current, [key]: event.target.value }))}
                    placeholder={key === "class_name" ? "六年级二班" : "自动识别"} />
                )}
              </label>
            ))}
            <label className="field">学科
              <select value={meta.subject} onChange={(event) => setMeta((current) => ({ ...current, subject: event.target.value }))}>
                {["数学", "语文", "英语", "物理", "化学", "生物", "科学", "历史", "地理", "政治"].map((subject) => <option key={subject}>{subject}</option>)}
              </select>
            </label>
            <label className="field">每份作业页数
              <select value={options.pages} onChange={(event) => setOptions((current) => ({ ...current, pages: Number(event.target.value) }))}>
                {[1, 2, 3, 4, 5, 6].map((count) => <option key={count} value={count}>{count} 页</option>)}
              </select>
            </label>
            {options.pages > 1 && <label className="field">上传顺序
              <select value={options.mode} onChange={(event) => setOptions((current) => ({ ...current, mode: event.target.value }))}>
                <option value="unordered">乱序：自动识别学号选取模板</option>
                <option value="ordered">顺序：前 {options.pages} 张为模板</option>
              </select>
            </label>}
            <fieldset className="field tier-rule">
              <legend>分层阈值（按每名学生正确率）</legend>
              <label>A 层 ≥<input type="number" min="1" max="100" step="1" required value={options.a_min}
                onChange={(event) => setOptions((current) => ({ ...current, a_min: event.target.value }))} />%</label>
              <label>C 层 &lt;<input type="number" min="1" max="100" step="1" required value={options.c_below}
                onChange={(event) => setOptions((current) => ({ ...current, c_below: event.target.value }))} />%</label>
              <small>其余为 B 层</small>
            </fieldset>
          </div>
        </fieldset>}
        <fieldset disabled={disabled} className="upload-fields upload-body">
          {job && <div className="batch-progress" aria-live="polite">
            <div className="batch-progress-heading"><strong>{completed ? "分析已完成" : job.status === "finalizing" ? "正在生成分层练习" : `已处理 ${finishedCount} / ${counts.total} ${unit}`}</strong><span>{job.template ? `${job.template.questions.length} 道原题${pages > 1 ? ` · 每份 ${pages} 页` : ""}` : "题目模板待建立"}</span></div>
            <progress value={finishedCount} max={counts.total} aria-label="作业处理进度" />
            <div className="batch-counts"><span className="valid">有效 {counts.valid}</span><span className="needs_review">待核查 {counts.needs_review}</span><span className="failed">失败 {counts.failed}</span><span>排除 {counts.excluded}</span><span>待分析 {counts.pending}</span></div>
            {pages > 1 && submissionCounts && <div className="batch-counts batch-students"><b>按学号合并为 {submissionCounts.total} 份</b><span className="valid">完整有效 {submissionCounts.valid}</span><span className="needs_review">待核查 {submissionCounts.needs_review}</span></div>}
            {reviewSubmissions.length > 0 && <ul className="batch-issues" aria-label="需核查的作业">
              {reviewSubmissions.map((submission) => <li key={submission.id}><b>{submissionLabel(submission, job)}</b>{submission.reason}</li>)}
            </ul>}
            {job.page_count_warning && !completed && <p className="batch-warning" role="status">{job.page_count_warning}</p>}
            {job.template?.homework_topic && <p className="batch-topic">{job.template.homework_topic}</p>}
            {job.template && <details className="batch-question-facts" onToggle={(event) => setTemplateExpanded(event.currentTarget.open)}><summary>题目模板</summary>{templateExpanded && <ol>{job.template.questions.map((question) => <li key={question.id}><strong><FactText>{question.stem}</FactText></strong>{question.options?.map((option, index) => <FactText key={index}>{option}</FactText>)}<FactText>{`参考答案：${question.reference_answer || "待确认"}`}</FactText>{question.answer_explanation && <FactText>{question.answer_explanation}</FactText>}</li>)}</ol>}</details>}
          </div>}
          {!completed && (!job || missingFiles > 0) && <div className="upload-drop"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => { event.preventDefault(); selectFiles(event.dataTransfer.files); }}>
            <ImagePlus size={28} />
            <div className="upload-controls">
              <button type="button" className="secondary" onClick={() => fileInput.current.click()}><ImagePlus size={15} />{job ? "重新选择图片" : "选择图片"}</button>
              <button type="button" className="text-button" onClick={() => folderInput.current.click()}>选择文件夹</button>
            </div>
            <small>{job ? `${missingFiles} 份待处理作业需要重新选择图片` : `${files.length} / ${MAX_FILES} 张 · JPEG / PNG / WebP`}</small>
          </div>}
          {!job && <p className="batch-note">{pages > 1
            ? `同一班级、同一次作业，每份 ${pages} 页。每页页眉需有“学号：xxx”，系统按学号合并同一学生的各页。${options.mode === "unordered"
              ? "上传顺序不限：先识别页眉学号，凑齐一名学生的全部页面后提取题目，会产生少量识别费用。"
              : `前 ${pages} 张用于提取题目，需覆盖第 1 至 ${pages} 页，其余顺序不限。`}`
            : "同一班级、同一次作业。每张图片需包含一份完整作业；页眉的“学号：xxx”会用于分层名单。"}</p>}
          <input ref={fileInput} hidden type="file" accept="image/jpeg,image/png,image/webp" multiple onChange={(event) => { selectFiles(event.target.files); event.target.value = ""; }} />
          <input ref={folderInput} hidden type="file" webkitdirectory="" multiple onChange={(event) => { selectFiles(Array.from(event.target.files).filter((file) => file.type.startsWith("image/"))); event.target.value = ""; }} />
          <input ref={replacementInput} hidden type="file" accept="image/jpeg,image/png,image/webp" onChange={(event) => { selectFiles(event.target.files, replacementId.current); event.target.value = ""; }} />
          <ul className="upload-files">
            {rows.map((row, index) => {
              const file = job ? files.find((item) => item.id === row.id) : files[index];
              const actionable = job && !completed && !["valid", "excluded", "processing"].includes(row.status);
              const submission = job ? submissionOf.get(row.id) : null;
              const excludable = !completed && (!job || !["valid", "processing", "excluded"].includes(row.status)
                || (row.status === "valid" && submission?.status !== "valid"));
              const isEditing = Boolean(job && editing && editing.id === row.id);
              const isTemplate = job ? templateItemIds.includes(row.id) && !job.template
                : (pages === 1 || options.mode === "ordered") && index < pages;
              return <li key={row.id || row.preview}>
                {file ? <img src={file.preview} alt="" loading="lazy" /> : <span className="upload-file-placeholder"><FileImage size={22} /></span>}
                <div className="upload-file-info"><b>{index + 1}. {row.name}</b>
                  {job ? <small className={`item-status ${row.status}`}>{ITEM_LABELS[row.status]}{isTemplate ? " · 提取题目" : ""}</small> : <small>{(file.file.size / 1024 / 1024).toFixed(2)} MiB{isTemplate ? " · 提取题目" : ""}</small>}
                  {pickable && row.probe && <small className="item-student">页眉学号 {row.probe.student_id || "未识别"}{row.probe.page ? ` · 第 ${row.probe.page} 页` : ""}</small>}
                  {pickable && USABLE.includes(row.status) && <label className="template-pick">
                    <input type="checkbox" checked={picked.includes(row.id)}
                      disabled={!picked.includes(row.id) && picked.length >= pages}
                      onChange={(event) => setPicked((current) => event.target.checked
                        ? [...current, row.id] : current.filter((id) => id !== row.id))} />用作模板
                  </label>}
                  {job && row.status === "valid" && !isEditing && <small className="item-student">
                    学号 {row.student_id || "未识别"}{pages > 1 && row.page ? ` · 第 ${row.page} 页` : ""}{row.student_id_edited ? " · 教师修正" : ""}
                  </small>}
                  {isEditing && <span className="student-id-edit">
                    <input aria-label={`${row.name} 的学号`} maxLength={32} autoFocus value={editing.value}
                      onChange={(event) => setEditing({ id: row.id, value: event.target.value })}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") { event.preventDefault(); if (editing.value.trim()) assignStudent(); }
                        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setEditing(null); }
                      }} />
                    <button type="button" className="secondary" disabled={!editing.value.trim()} onClick={assignStudent}>保存</button>
                    <button type="button" className="text-button" onClick={() => setEditing(null)}>取消</button>
                  </span>}
                  {(row.reason || fileErrors[row.id]) && <small className="item-reason">{fileErrors[row.id] || row.reason}</small>}
                  {file && job && file.file.name !== row.name && <small>替换为：{file.file.name}</small>}
                  {row.questions?.length > 0 && job.template && <QuestionFacts questions={row.questions} template={job.template} />}
                </div>
                <div className="upload-row-actions">
                  {job && !completed && row.status === "valid" && !isEditing && <button type="button" className="close-button" title={`修改 ${row.name} 的学号`} aria-label={`修改 ${row.name} 的学号`} onClick={() => setEditing({ id: row.id, value: row.student_id || "" })}><PencilLine size={15} /></button>}
                  {actionable && <>
                    <button type="button" className="close-button" title={`重试 ${row.name}`} aria-label={`重试 ${row.name}`} disabled={!file} onClick={() => retry(row)}><RefreshCw size={15} /></button>
                    <button type="button" className="close-button" title={`替换 ${row.name}`} aria-label={`替换 ${row.name}`} onClick={() => { replacementId.current = row.id; replacementInput.current.click(); }}><ImagePlus size={15} /></button>
                  </>}
                  {excludable && <button type="button" className="close-button" title={`${job ? "排除" : "移除"} ${row.name}`} aria-label={`${job ? "排除" : "移除"} ${row.name}`} onClick={() => {
                    if (job) return exclude(row);
                    URL.revokeObjectURL(file.preview);
                    urls.current.delete(file.preview);
                    setFiles((items) => items.filter((item) => item !== file));
                    setError("");
                  }}><Trash2 size={15} /></button>}
                </div>
              </li>;
            })}
          </ul>
          {job && (counts.needs_review + counts.failed + counts.excluded + (submissionCounts?.needs_review || 0) > 0) && <p className="batch-note">{pages > 1
            ? "缺页、重复页、未识别学号或含异常页的学生不计入学情统计与分层；可修改学号或排除多余页面。"
            : "待核查、失败及已排除的作业不计入学情统计。"}</p>}
        </fieldset>
        {(error || job?.error) && <p className="upload-error" role="alert">{error || job.error}</p>}
        <p className="upload-progress" aria-live="polite">{restoring ? "正在恢复分析记录…" : progress || (remoteBusy ? "正在等待分析结果…" : "")}</p>
        <div className="modal-actions batch-actions">
          {job ? <button type="button" className="text-button" disabled={disabled} onClick={newAnalysis}><Plus size={15} />另建分析</button> : <button type="button" className="secondary" disabled={disabled} onClick={onClose}>取消</button>}
          {!completed && failedRows.length > 0 && <button type="button" className="secondary" disabled={disabled || !retryableFailures.length} title={retryableFailures.length ? `重试已选择原图的 ${retryableFailures.length} 份失败作业` : "请先重新选择失败作业的原图"} onClick={retryFailed}><RefreshCw size={15} />重试失败项（{failedRows.length}）</button>}
          {canFinalize ? <button type="button" className="primary" disabled={disabled} onClick={() => run(() => finalize(job))}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}汇总 {submissionCounts.valid} 份有效作业</button> : <button type="submit" className="primary" disabled={disabled || (!job && !files.length)}>{disabled ? <LoaderCircle className="spin" size={15} /> : <Upload size={15} />}{disabled ? "正在分析" : completed ? "查看分析报告" : manualTemplate ? `用所选 ${pages} 张建立模板` : job ? "继续分析" : "开始分析"}</button>}
        </div>
      </form>
    </dialog>
  );
}
