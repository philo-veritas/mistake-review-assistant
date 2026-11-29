import { useEffect, useRef, useState } from "react";
import { ImagePlus, LoaderCircle, PencilLine, RefreshCw, Trash2, Upload, X } from "lucide-react";
import { compressedDataUrl } from "./imageCompression.js";

const MAX_FILES = 300;
const MAX_BODY_BYTES = 10 * 1024 * 1024;
const ITEM_LABELS = {
  pending: "待批改", processing: "批改中", valid: "已完成",
  needs_review: "待核查", failed: "批改失败", excluded: "已排除",
};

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

// Returned practice pages: each image is one page of one student's tier sheet.
export default function PracticeUploadDialog({ caseId, jobId = null, onClose, onChanged }) {
  const [files, setFiles] = useState([]);
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState(Boolean(jobId));
  const [error, setError] = useState("");
  const [progress, setProgress] = useState("");
  const [editing, setEditing] = useState(null);
  const dialog = useRef(null);
  const fileInput = useRef(null);
  const urls = useRef(new Set());
  const lock = useRef(false);

  useEffect(() => {
    dialog.current.showModal();
    let cancelled = false;
    if (jobId) {
      request(`/api/practice-jobs/${jobId}`)
        .then((data) => { if (!cancelled) setJob(data); })
        .catch((cause) => { if (!cancelled) setError(cause.message); })
        .finally(() => { if (!cancelled) setBusy(false); });
    }
    return () => {
      cancelled = true;
      urls.current.forEach((url) => URL.revokeObjectURL(url));
    };
  }, []);

  async function run(task) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await task();
    } catch (cause) {
      setError(cause instanceof TypeError ? "连接中断，请重试。" : cause.message);
    } finally {
      lock.current = false;
      setBusy(false);
      setProgress("");
    }
  }

  function selectFiles(incoming) {
    const picked = Array.from(incoming);
    if (picked.some((file) => !["image/jpeg", "image/png", "image/webp"].includes(file.type)))
      return setError("仅支持 JPEG、PNG 和 WebP 图片。");
    if (picked.some((file) => file.size > 15 * 1024 * 1024)) return setError("单张图片不能超过 15 MiB。");
    if (files.length + picked.length > MAX_FILES) return setError(`一次最多上传 ${MAX_FILES} 张练习图片。`);
    setError("");
    setFiles((current) => [...current, ...picked.map((file) => {
      const preview = URL.createObjectURL(file);
      urls.current.add(preview);
      return { file, preview, id: null };
    })]);
  }

  async function grade(current, rows, selected) {
    const items = [];
    for (const row of rows) {
      const file = selected.find((item) => item.id === row.id);
      if (!file) continue;
      setProgress(`正在压缩 ${row.name}`);
      try {
        items.push({ id: row.id, url: await compressedDataUrl(file, true), name: file.file.name });
      } catch (cause) {
        setError(cause.message);
      }
    }
    const groups = [];
    let group = [];
    for (const item of items) {
      if (group.length === 4 || (group.length && new Blob([JSON.stringify({ items: [...group, item] })]).size > MAX_BODY_BYTES)) {
        groups.push(group);
        group = [];
      }
      group.push(item);
    }
    if (group.length) groups.push(group);
    let done = 0;
    for (const entries of groups) {
      setProgress(`正在批改第 ${done + 1}–${done + entries.length} 张，共 ${items.length} 张`);
      try {
        current = await request(`/api/practice-jobs/${current.id}/batch`, "POST", { items: entries });
      } catch (cause) {
        setError(cause instanceof TypeError ? "部分请求连接中断，可重试失败项。" : cause.message);
        current = await request(`/api/practice-jobs/${current.id}`);
      }
      setJob(current);
      done += entries.length;
    }
    return current;
  }

  function start(event) {
    event.preventDefault();
    if (!files.length) return;
    run(async () => {
      const created = await request(`/api/cases/${encodeURIComponent(caseId)}/practice-jobs`, "POST", {
        files: files.map((item) => ({ name: item.file.name })),
      });
      const selected = files.map((item, index) => ({ ...item, id: created.items[index].id }));
      setFiles(selected);
      setJob(created);
      await grade(created, created.items, selected);
      onChanged();
    });
  }

  function retryFailed() {
    run(async () => {
      await grade(job, job.items.filter((item) => ["failed", "needs_review"].includes(item.status)), files);
      onChanged();
    });
  }

  function patchItem(item, body) {
    run(async () => {
      setJob(await request(`/api/practice-jobs/${job.id}/items/${item.id}`, "PATCH", body));
      setEditing(null);
      onChanged();
    });
  }

  const counts = job?.counts;
  const submissionOf = new Map((job?.submissions || []).flatMap((submission) => submission.item_ids.map((id) => [id, submission])));
  const issues = (job?.submissions || []).filter((submission) => submission.status === "needs_review");
  const retryable = job ? job.items.filter((item) => ["failed", "needs_review"].includes(item.status)
    && files.some((file) => file.id === item.id)) : [];
  const rows = job ? job.items : files.map((item, index) => ({ id: `new-${index}`, name: item.file.name, status: null }));

  return (
    <dialog className="upload-dialog practice-dialog" ref={dialog}
      onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
      <div className="modal-head">
        <div><div className="eyebrow">PRACTICE RETURN</div><h2>{job ? "练习批改进度" : "上传练习完成情况"}</h2></div>
        <button className="close-button" title="关闭" aria-label="关闭" disabled={busy} onClick={onClose}><X size={18} /></button>
      </div>
      <form onSubmit={start}>
        <fieldset className="upload-fields" disabled={busy}>
          {!job && <>
            <p className="batch-note">每张图片为一名学生 A/B/C 层练习卷的一页，页眉需写清学号。系统按学号合并各页，对照名单核对层级，并以审核后的答案批改；上传顺序不限。</p>
            <div className="upload-drop">
              <ImagePlus size={26} />
              <button type="button" className="secondary" onClick={() => fileInput.current.click()}>选择练习图片</button>
              <small>{files.length} / {MAX_FILES} 张 · JPEG / PNG / WebP</small>
            </div>
            <input ref={fileInput} hidden type="file" multiple accept="image/jpeg,image/png,image/webp"
              onChange={(event) => { selectFiles(event.target.files); event.target.value = ""; }} />
          </>}
          {job && <div className="batch-progress">
            <div className="batch-progress-heading">
              <strong>已处理 {counts.total - counts.pending - counts.processing} / {counts.total} 张</strong>
              <span>按学号合并为 {job.submission_counts.total} 份</span>
            </div>
            <progress max={counts.total} value={counts.total - counts.pending - counts.processing} />
            <div className="batch-counts">
              <span className="valid">完整有效 {job.submission_counts.valid} 人</span>
              <span className="needs_review">待核查 {job.submission_counts.needs_review}</span>
              <span className="failed">失败 {counts.failed} 张</span>
              <span>排除 {counts.excluded} 张</span>
            </div>
            {issues.length > 0 && <ul className="batch-issues" aria-label="需核查的练习">
              {issues.map((submission) => <li key={submission.id}>
                <b>{submission.student_id ? `学号 ${submission.student_id}` : `第 ${job.items.findIndex((item) => item.id === submission.item_ids[0]) + 1} 张图片`}</b>
                {submission.reason}
              </li>)}
            </ul>}
          </div>}
          <ul className="upload-files">
            {rows.map((row, index) => {
              const file = job ? files.find((item) => item.id === row.id) : files[index];
              const submission = submissionOf.get(row.id);
              const isEditing = Boolean(job && editing && editing.id === row.id);
              const excludable = job && row.status !== "excluded" && row.status !== "processing"
                && (row.status !== "valid" || submission?.status !== "valid");
              return <li key={row.id}>
                {file ? <img src={file.preview} alt="" loading="lazy" /> : <span className="upload-file-placeholder"><ImagePlus size={20} /></span>}
                <div className="upload-file-info">
                  <b>{index + 1}. {row.name}</b>
                  {job ? <small className={`item-status ${row.status}`}>{ITEM_LABELS[row.status]}</small>
                    : <small>{(file.file.size / 1024 / 1024).toFixed(2)} MiB</small>}
                  {row.status === "valid" && !isEditing && <small className="item-student">
                    学号 {row.student_id || "未识别"} · {row.tier} 层{row.page ? ` · 第 ${row.page} 页` : ""}{row.student_id_edited ? " · 教师修正" : ""}
                  </small>}
                  {isEditing && <span className="student-id-edit">
                    <input aria-label={`${row.name} 的学号`} maxLength={32} autoFocus value={editing.value}
                      onChange={(event) => setEditing({ id: row.id, value: event.target.value })}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") { event.preventDefault(); if (editing.value.trim()) patchItem(row, { action: "assign_student", student_id: editing.value.trim() }); }
                        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setEditing(null); }
                      }} />
                    <button type="button" className="secondary" disabled={!editing.value.trim()}
                      onClick={() => patchItem(row, { action: "assign_student", student_id: editing.value.trim() })}>保存</button>
                    <button type="button" className="text-button" onClick={() => setEditing(null)}>取消</button>
                  </span>}
                  {row.reason && <small className="item-reason">{row.reason}</small>}
                </div>
                <div className="upload-row-actions">
                  {row.status === "valid" && !isEditing && <button type="button" className="close-button"
                    title={`修改 ${row.name} 的学号`} aria-label={`修改 ${row.name} 的学号`}
                    onClick={() => setEditing({ id: row.id, value: row.student_id || "" })}><PencilLine size={15} /></button>}
                  {excludable && <button type="button" className="close-button" title={`排除 ${row.name}`} aria-label={`排除 ${row.name}`}
                    onClick={() => patchItem(row, { action: "exclude" })}><Trash2 size={15} /></button>}
                  {!job && <button type="button" className="close-button" title={`移除 ${row.name}`} aria-label={`移除 ${row.name}`}
                    onClick={() => {
                      URL.revokeObjectURL(file.preview);
                      urls.current.delete(file.preview);
                      setFiles((items) => items.filter((item) => item !== file));
                    }}><Trash2 size={15} /></button>}
                </div>
              </li>;
            })}
          </ul>
          {job && job.items.some((item) => item.status === "pending" && !files.some((file) => file.id === item.id)) &&
            <p className="batch-note">刷新后原图不会保留；未批改的页面请排除，并在新的回传中重新上传。</p>}
        </fieldset>
        {error && <p className="upload-error" role="alert">{error}</p>}
        <p className="upload-progress" aria-live="polite">{progress}</p>
        <div className="modal-actions batch-actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>{job ? "完成" : "取消"}</button>
          {job && retryable.length > 0 && <button type="button" className="secondary" disabled={busy} onClick={retryFailed}>
            <RefreshCw size={15} />重试异常页（{retryable.length}）</button>}
          {!job && <button type="submit" className="primary" disabled={busy || !files.length}>
            {busy ? <LoaderCircle className="spin" size={15} /> : <Upload size={15} />}{busy ? "正在批改" : `批改 ${files.length} 张练习`}
          </button>}
        </div>
      </form>
    </dialog>
  );
}
