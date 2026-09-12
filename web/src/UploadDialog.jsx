import { useEffect, useRef, useState } from "react";
import { ImagePlus, LoaderCircle, Trash2, Upload, X } from "lucide-react";

async function compressedDataUrl(item, batch) {
  const image = new Image();
  await new Promise((resolve, reject) => {
    image.onload = resolve;
    image.onerror = () =>
      reject(new Error(`${item.file.name} 无法读取，请转换图片格式。`));
    image.src = item.preview;
  });
  const scale = Math.min(
    1,
    (batch ? 1280 : 1600) / Math.max(image.naturalWidth, image.naturalHeight),
  );
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
  canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("浏览器无法处理图片。");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
  const url = canvas.toDataURL("image/jpeg", batch ? 0.72 : 0.82);
  canvas.width = 0;
  canvas.height = 0;
  if (((url.length - url.indexOf(",") - 1) * 3) / 4 < item.file.size)
    return url;
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("图片读取失败。"));
    reader.readAsDataURL(item.file);
  });
}

export default function UploadDialog({ onClose, onComplete }) {
  const [files, setFiles] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [progress, setProgress] = useState("");
  const [meta, setMeta] = useState({
    class_name: "",
    subject: "数学",
    grade: "六年级",
    homework_topic: "",
  });
  const dialog = useRef(null);
  const fileInput = useRef(null);
  const folderInput = useRef(null);
  const urls = useRef(new Set());
  const lock = useRef(false);

  useEffect(() => {
    dialog.current.showModal();
    return () => urls.current.forEach((url) => URL.revokeObjectURL(url));
  }, []);

  function selectFiles(incoming) {
    if (lock.current) return;
    const additions = Array.from(incoming).filter(
      (file) =>
        !files.some(
          (item) =>
            item.file.name === file.name &&
            item.file.size === file.size &&
            item.file.lastModified === file.lastModified,
        ),
    );
    if (!additions.length) return;
    const all = [...files.map((item) => item.file), ...additions];
    if (
      additions.some(
        (file) =>
          !["image/jpeg", "image/png", "image/webp"].includes(file.type),
      )
    )
      return setError("仅支持 JPEG、PNG 和 WebP 图片。");
    if (all.length > 6) return setError("一次最多分析 6 张作业图片。");
    if (all.some((file) => file.size > 15 * 1024 * 1024))
      return setError("单张图片不能超过 15 MiB。");
    if (all.reduce((sum, file) => sum + file.size, 0) > 40 * 1024 * 1024)
      return setError("图片总大小不能超过 40 MiB。");
    setFiles((current) => [
      ...current,
      ...additions.map((file) => {
        const preview = URL.createObjectURL(file);
        urls.current.add(preview);
        return { file, preview };
      }),
    ]);
    setError("");
  }

  async function submit(event) {
    event.preventDefault();
    if (lock.current) return;
    if (!files.length) return setError("请先选择作业图片。");
    const context = Object.fromEntries(
      Object.entries(meta).map(([key, value]) => [key, value.trim()]),
    );
    if (
      Object.entries(context).some(
        ([key, value]) => key !== "homework_topic" && !value,
      )
    )
      return setError("请填写完整的班级与作业信息。");
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const images = [];
      for (const [index, item] of files.entries()) {
        setProgress(`正在处理图片 ${index + 1} / ${files.length}`);
        images.push({
          url: await compressedDataUrl(item, files.length > 1),
          file_type: "image",
        });
      }
      const body = JSON.stringify({ images, meta: context });
      if (new Blob([body]).size > 10 * 1024 * 1024)
        throw new Error("压缩后的图片仍超过 10 MiB，请减少图片数量。");
      setProgress("正在分析作业并生成分层练习…");
      const response = await fetch("/api/cases/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
      });
      const data = await response.json().catch(() => {
        throw new Error("服务暂时不可用，请稍后重试。");
      });
      if (!response.ok) throw new Error(data.error || "分析失败，请稍后重试。");
      onComplete(data);
    } catch (cause) {
      setError(
        cause instanceof TypeError
          ? "连接中断，请确认网络后重试。"
          : cause.message,
      );
      setProgress("已保留图片和作业信息。");
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }

  return (
    <dialog
      className="upload-dialog"
      ref={dialog}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
      onPaste={(event) => {
        const images = Array.from(event.clipboardData.files).filter((file) =>
          file.type.startsWith("image/"),
        );
        if (images.length) {
          event.preventDefault();
          selectFiles(images);
        }
      }}
    >
      <div className="modal-head">
        <div>
          <div className="eyebrow">NEW ANALYSIS</div>
          <h2>新建作业分析</h2>
        </div>
        <button
          className="close-button"
          title="关闭"
          aria-label="关闭"
          disabled={busy}
          onClick={onClose}
        >
          <X size={18} />
        </button>
      </div>
      <form onSubmit={submit}>
        <fieldset disabled={busy} className="upload-fields">
          <div className="upload-context">
            {[
              ["class_name", "班级"],
              ["grade", "年级"],
              ["homework_topic", "作业主题（选填）"],
            ].map(([key, label]) => (
              <label
                className={key === "homework_topic" ? "wide field" : "field"}
                key={key}
              >
                {label}
                {key === "grade" ? (
                  <select
                    required
                    value={meta.grade}
                    onChange={(event) =>
                      setMeta((current) => ({
                        ...current,
                        grade: event.target.value,
                      }))
                    }
                  >
                    {[
                      [
                        "小学",
                        ["一年级", "二年级", "三年级", "四年级", "五年级", "六年级"],
                      ],
                      ["初中", ["初一", "初二", "初三"]],
                      ["高中", ["高一", "高二", "高三"]],
                    ].map(([stage, grades]) => (
                      <optgroup key={stage} label={stage}>
                        {grades.map((grade) => (
                          <option key={grade} value={grade}>
                            {grade}
                          </option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                ) : (
                  <input
                    required={key !== "homework_topic"}
                    maxLength={240}
                    value={meta[key]}
                    onChange={(event) =>
                      setMeta((current) => ({
                        ...current,
                        [key]: event.target.value,
                      }))
                    }
                    placeholder={
                      key === "class_name"
                        ? "六年级二班"
                        : key === "homework_topic"
                          ? "自动识别"
                          : ""
                    }
                  />
                )}
              </label>
            ))}
            <label className="field">
              学科
              <select
                value={meta.subject}
                onChange={(event) =>
                  setMeta((current) => ({
                    ...current,
                    subject: event.target.value,
                  }))
                }
              >
                {[
                  "数学",
                  "语文",
                  "英语",
                  "物理",
                  "化学",
                  "生物",
                  "科学",
                  "历史",
                  "地理",
                  "政治",
                ].map((subject) => (
                  <option key={subject}>{subject}</option>
                ))}
              </select>
            </label>
          </div>
          <div
            className="upload-drop"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              selectFiles(event.dataTransfer.files);
            }}
          >
            <ImagePlus size={28} />
            <div className="upload-controls">
              <button
                type="button"
                className="secondary"
                onClick={() => fileInput.current.click()}
              >
                <ImagePlus size={15} />
                选择图片
              </button>
              <button
                type="button"
                className="text-button"
                onClick={() => folderInput.current.click()}
              >
                选择文件夹
              </button>
            </div>
            <small>{files.length} / 6 张 · JPEG / PNG / WebP</small>
          </div>
          <input
            ref={fileInput}
            hidden
            type="file"
            accept="image/jpeg,image/png,image/webp"
            multiple
            onChange={(event) => {
              selectFiles(event.target.files);
              event.target.value = "";
            }}
          />
          <input
            ref={folderInput}
            hidden
            type="file"
            webkitdirectory=""
            multiple
            onChange={(event) => {
              selectFiles(
                Array.from(event.target.files).filter((file) =>
                  file.type.startsWith("image/"),
                ),
              );
              event.target.value = "";
            }}
          />
          <ul className="upload-files">
            {files.map((item, index) => (
              <li key={item.preview}>
                <img src={item.preview} alt="" />
                <span>
                  {item.file.name}
                  <small>{(item.file.size / 1024 / 1024).toFixed(2)} MiB</small>
                </span>
                <button
                  className="close-button"
                  type="button"
                  title={`移除 ${item.file.name}`}
                  aria-label={`移除 ${item.file.name}`}
                  onClick={() => {
                    URL.revokeObjectURL(item.preview);
                    urls.current.delete(item.preview);
                    setFiles((items) =>
                      items.filter((_, position) => position !== index),
                    );
                    setError("");
                  }}
                >
                  <Trash2 size={16} />
                </button>
              </li>
            ))}
          </ul>
        </fieldset>
        {error && (
          <p className="upload-error" role="alert">
            {error}
          </p>
        )}
        <p className="upload-progress" aria-live="polite">
          {progress}
        </p>
        <div className="modal-actions">
          <button
            type="button"
            className="secondary"
            disabled={busy}
            onClick={onClose}
          >
            取消
          </button>
          <button type="submit" className="primary" disabled={busy}>
            {busy ? (
              <LoaderCircle className="spin" size={15} />
            ) : (
              <Upload size={15} />
            )}
            {busy ? "正在分析" : "开始分析"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
