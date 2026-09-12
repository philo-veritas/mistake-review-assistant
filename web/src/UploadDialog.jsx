import { useEffect, useRef, useState } from "react";
import { Check, FileImage, ImagePlus, LoaderCircle, Plus, RefreshCw, Trash2, Upload, X } from "lucide-react";
import { mathMarkup } from "./math.js";
import { compressedDataUrl } from "./imageCompression.js";

const CURRENT_JOB_KEY = "homework-analysis-job-v1";
const ITEM_LABELS = {
  pending: "待分析", processing: "分析中", valid: "已完成",
  needs_review: "待核查", failed: "分析失败", excluded: "已排除",
};
const DEFAULT_META = { class_name: "", subject: "数学", grade: "六年级", homework_topic: "" };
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
    if (retained.length + attached.length > 60) return setError("一次最多分析 60 张作业图片。");
    if ([...retained, ...attached].reduce((sum, item) => sum + item.file.size, 0) > 300 * 1024 * 1024)
      return setError("图片总大小不能超过 300 MiB。");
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

  async function sendBatch(current, rows, selectedFiles) {
    const items = [];
    for (const row of rows) {
      const file = selectedFiles.find((item) => item.id === row.id);
      if (!file) continue;
      setProgress(`正在处理 ${row.name}`);
      try {
        const url = await compressedDataUrl(file, current.items.length > 1);
        if (new Blob([JSON.stringify({ items: [{ id: row.id, url, name: file.file.name }] })]).size > 10 * 1024 * 1024)
          throw new Error("压缩后仍超过 10 MiB，请替换较小的图片。");
        items.push({ id: row.id, url, name: file.file.name });
        setFileErrors((errors) => { const next = { ...errors }; delete next[row.id]; return next; });
      } catch (cause) {
        setFileErrors((errors) => ({ ...errors, [row.id]: cause.message }));
      }
    }
    if (!items.length) return current;
    // Bound each request by serialized size as well as image count.
    const groups = [];
    let group = [];
    for (const item of items) {
      if (group.length && new Blob([JSON.stringify({ items: [...group, item] })]).size > 10 * 1024 * 1024) {
        groups.push(group);
        group = [];
      }
      group.push(item);
    }
    if (group.length) groups.push(group);
    for (const entries of groups) {
      setProgress(current.template ? `正在核对与批改 ${entries.length} 份作业` : "正在提取题目并分析第一份作业");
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

  async function continueAnalysis(current, selectedFiles = files) {
    if (!current.template) {
      const first = current.items.find((item) => item.status !== "excluded");
      if (!first || !selectedFiles.some((item) => item.id === first.id)) {
        setError("请重新选择第一份作业图片，或排除后使用下一份建立题目模板。");
        return;
      }
      current = await sendBatch(current, [first], selectedFiles);
      if (!current.template) {
        setError(current.items.find((item) => item.id === first.id)?.reason || "第一份作业尚未建立题目模板，请重试、替换或排除该图片。");
        return;
      }
    }
    const remaining = current.items.filter((item) => item.status === "pending" && selectedFiles.some((file) => file.id === item.id));
    for (let index = 0; index < remaining.length; index += 4) {
      current = await sendBatch(current, remaining.slice(index, index + 4), selectedFiles);
      if (current.status === "analyzing") return;
    }
    if (current.items.every((item) => item.status === "valid")) await finalize(current);
  }

  async function submit(event) {
    event.preventDefault();
    if (job) return run(() => completed ? openReport(job) : continueAnalysis(job));
    if (!files.length) return setError("请先选择作业图片。");
    const context = Object.fromEntries(Object.entries(meta).map(([key, value]) => [key, value.trim()]));
    if (Object.entries(context).some(([key, value]) => key !== "homework_topic" && !value))
      return setError("请填写完整的班级与作业信息。");
    await run(async () => {
      const created = await mutate("/api/analysis-jobs", "POST", { meta: context, files: files.map((item) => ({ name: item.file.name })) });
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
    setTemplateExpanded(false);
    requestVersion.current += 1;
    setJob(null);
    rememberedJob(null);
    setError("");
    setProgress("");
  }

  async function retry(row) {
    await run(async () => {
      const current = await sendBatch(job, [row], files);
      if (current.template) await continueAnalysis(current);
    });
  }

  async function retryFailed() {
    await run(async () => {
      let current = job;
      let remaining = retryableFailures;
      const missing = failedRows.length - remaining.length;
      if (missing) setError(`本次重试 ${remaining.length} 份，另有 ${missing} 份失败作业需要重新选择原图。`);
      if (!current.template) {
        const first = remaining[0];
        if (!first) return;
        current = await sendBatch(current, [first], files);
        if (current.status === "analyzing") return;
        if (!current.template) {
          setError(current.items.find((item) => item.id === first.id)?.reason || "题目模板尚未建立，请核查第一份作业。");
          return;
        }
        remaining = remaining.slice(1);
      }
      for (let index = 0; index < remaining.length; index += 4) {
        current = await sendBatch(current, remaining.slice(index, index + 4), files);
        if (current.status === "analyzing") return;
      }
      if (current.items.every((item) => item.status === "valid")) await finalize(current);
    });
  }

  async function exclude(row) {
    await run(() => mutate(`/api/analysis-jobs/${job.id}/items/${row.id}`, "PATCH", { action: "exclude" }));
  }

  const rows = job ? job.items : files.map((item) => ({ name: item.file.name, preview: item.preview }));
  const counts = job?.counts;
  const finishedCount = counts ? counts.valid + counts.needs_review + counts.failed + counts.excluded : 0;
  const canFinalize = counts?.valid > 0 && !counts.pending && !counts.processing && !completed;
  const missingFiles = job?.items.filter((item) => ["pending", "failed", "needs_review"].includes(item.status) && !files.some((file) => file.id === item.id)).length || 0;
  const templateItemId = job?.items.find((item) => item.status !== "excluded")?.id;
  const failedRows = job?.items.filter((item) => item.status === "failed") || [];
  const retryableFailures = failedRows.filter((item) => files.some((file) => file.id === item.id)
    && (job.template || item.id === templateItemId));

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
          </div>
        </fieldset>}
        <fieldset disabled={disabled} className="upload-fields upload-body">
          {job && <div className="batch-progress" aria-live="polite">
            <div className="batch-progress-heading"><strong>{completed ? "分析已完成" : job.status === "finalizing" ? "正在生成分层练习" : `已处理 ${finishedCount} / ${counts.total} 份`}</strong><span>{job.template ? `${job.template.questions.length} 道原题` : "题目模板待建立"}</span></div>
            <progress value={finishedCount} max={counts.total} aria-label="作业处理进度" />
            <div className="batch-counts"><span className="valid">有效 {counts.valid}</span><span className="needs_review">待核查 {counts.needs_review}</span><span className="failed">失败 {counts.failed}</span><span>排除 {counts.excluded}</span><span>待分析 {counts.pending}</span></div>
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
            <small>{job ? `${missingFiles} 份待处理作业需要重新选择图片` : `${files.length} / 60 张 · JPEG / PNG / WebP`}</small>
          </div>}
          {!job && <p className="batch-note">同一班级、同一次作业。每张图片需包含一份完整作业。</p>}
          <input ref={fileInput} hidden type="file" accept="image/jpeg,image/png,image/webp" multiple onChange={(event) => { selectFiles(event.target.files); event.target.value = ""; }} />
          <input ref={folderInput} hidden type="file" webkitdirectory="" multiple onChange={(event) => { selectFiles(Array.from(event.target.files).filter((file) => file.type.startsWith("image/"))); event.target.value = ""; }} />
          <input ref={replacementInput} hidden type="file" accept="image/jpeg,image/png,image/webp" onChange={(event) => { selectFiles(event.target.files, replacementId.current); event.target.value = ""; }} />
          <ul className="upload-files">
            {rows.map((row, index) => {
              const file = job ? files.find((item) => item.id === row.id) : files[index];
              const actionable = job && !completed && !["valid", "excluded", "processing"].includes(row.status);
              return <li key={row.id || row.preview}>
                {file ? <img src={file.preview} alt="" loading="lazy" /> : <span className="upload-file-placeholder"><FileImage size={22} /></span>}
                <div className="upload-file-info"><b>{index + 1}. {row.name}</b>
                  {job ? <small className={`item-status ${row.status}`}>{ITEM_LABELS[row.status]}{row.id === templateItemId && !job.template ? " · 基础分析" : ""}</small> : <small>{(file.file.size / 1024 / 1024).toFixed(2)} MiB{index === 0 ? " · 基础分析" : ""}</small>}
                  {(row.reason || fileErrors[row.id]) && <small className="item-reason">{fileErrors[row.id] || row.reason}</small>}
                  {file && job && file.file.name !== row.name && <small>替换为：{file.file.name}</small>}
                  {row.questions?.length > 0 && job.template && <QuestionFacts questions={row.questions} template={job.template} />}
                </div>
                <div className="upload-row-actions">
                  {actionable && <>
                    <button type="button" className="close-button" title={`重试 ${row.name}`} aria-label={`重试 ${row.name}`} disabled={!file || (!job.template && row.id !== templateItemId)} onClick={() => retry(row)}><RefreshCw size={15} /></button>
                    <button type="button" className="close-button" title={`替换 ${row.name}`} aria-label={`替换 ${row.name}`} onClick={() => { replacementId.current = row.id; replacementInput.current.click(); }}><ImagePlus size={15} /></button>
                  </>}
                  {!completed && !["valid", "processing", "excluded"].includes(row.status) && <button type="button" className="close-button" title={`${job ? "排除" : "移除"} ${row.name}`} aria-label={`${job ? "排除" : "移除"} ${row.name}`} onClick={() => {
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
          {job && (counts.needs_review + counts.failed + counts.excluded > 0) && <p className="batch-note">待核查、失败及已排除的作业不计入学情统计。</p>}
        </fieldset>
        {(error || job?.error) && <p className="upload-error" role="alert">{error || job.error}</p>}
        <p className="upload-progress" aria-live="polite">{restoring ? "正在恢复分析记录…" : progress || (remoteBusy ? "正在等待分析结果…" : "")}</p>
        <div className="modal-actions batch-actions">
          {job ? <button type="button" className="text-button" disabled={disabled} onClick={newAnalysis}><Plus size={15} />另建分析</button> : <button type="button" className="secondary" disabled={disabled} onClick={onClose}>取消</button>}
          {!completed && failedRows.length > 0 && <button type="button" className="secondary" disabled={disabled || !retryableFailures.length} title={retryableFailures.length ? `重试已选择原图的 ${retryableFailures.length} 份失败作业` : "请先重新选择失败作业的原图"} onClick={retryFailed}><RefreshCw size={15} />重试失败项（{failedRows.length}）</button>}
          {canFinalize ? <button type="button" className="primary" disabled={disabled} onClick={() => run(() => finalize(job))}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />}汇总 {counts.valid} 份有效作业</button> : <button type="submit" className="primary" disabled={disabled || (!job && !files.length)}>{disabled ? <LoaderCircle className="spin" size={15} /> : <Upload size={15} />}{disabled ? "正在分析" : completed ? "查看分析报告" : job ? "继续分析" : "开始分析"}</button>}
        </div>
      </form>
    </dialog>
  );
}
