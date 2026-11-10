import React, { useEffect, useRef, useState } from "react";
import { Check, Eye, EyeOff, LoaderCircle, X } from "lucide-react";
import { adminRequest } from "./adminApi.js";

export default function AdminAccountDialog({ action, account, onClose, onChanged, onView, onAuthExpired }) {
  const dialog = useRef(null);
  const request = useRef(null);
  const alive = useRef(true);
  const locked = useRef(false);
  const [username, setUsername] = useState("");
  const [accountType, setAccountType] = useState("teacher");
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [field, setField] = useState("");
  const [created, setCreated] = useState(null);
  const create = action === "create";
  const reset = action === "password";
  const disable = action === "disable";
  const title = create ? "创建账号" : reset ? `重置 ${account.username} 的密码` : `${disable ? "停用" : "启用"} ${account.username}？`;

  useEffect(() => {
    alive.current = true;
    const previous = document.activeElement;
    dialog.current.showModal();
    return () => {
      alive.current = false;
      request.current?.abort();
      if (previous?.isConnected) previous.focus();
    };
  }, []);

  useEffect(() => {
    if (field) dialog.current.querySelector(`[name="${field}"]`)?.focus();
  }, [field, error]);

  function close() {
    if (locked.current) return;
    if (!created && (username || password || confirmation) && !window.confirm("放弃尚未提交的内容？")) return;
    setPassword(""); setConfirmation(""); onClose();
  }

  async function submit(event) {
    event.preventDefault();
    if (locked.current) return;
    setError(""); setField("");
    const normalized = username.trim().toLowerCase();
    if (create && (!/^[\p{L}\p{N}._-]{3,64}$/u.test(normalized))) {
      setField("username"); setError("用户名须为 3～64 位字母、数字、点、下划线或短横线。"); return;
    }
    if ((create || reset) && (password.length < 8 || password.length > 256)) {
      setField("password"); setError("密码长度须为 8～256 位。"); return;
    }
    if ((create || reset) && password !== confirmation) {
      setField("confirmation"); setError("两次输入的密码不一致。"); return;
    }
    locked.current = true;
    setBusy(true);
    const controller = new AbortController();
    request.current = controller;
    const timeout = setTimeout(() => controller.abort(), 30000);
    try {
      const url = create ? "/api/admin/accounts" : `/api/admin/accounts/${account.id}${reset ? "/reset-password" : ""}`;
      const body = create ? { username: normalized, password, account_type: accountType } : reset ? { password } : { disabled: disable };
      const result = await adminRequest(url, { method: create || reset ? "POST" : "PATCH", body, signal: controller.signal });
      if (!alive.current) return;
      setPassword(""); setConfirmation(""); setVisible(false);
      if (create) { setUsername(""); setCreated(result.account); onChanged(`已创建 ${result.account.username}`); }
      else { onChanged(reset ? "密码已重置，原登录会话已失效。" : disable ? "账号已停用。" : "账号已启用。"); onClose(); }
    } catch (cause) {
      if (!alive.current) return;
      if (cause.status === 401) onAuthExpired();
      else {
        setError(cause.status ? cause.message : "操作结果待确认，请先刷新账号信息核对结果，再决定是否重试。");
        if (cause.status === 409) setField("username");
      }
    } finally {
      clearTimeout(timeout);
      locked.current = false;
      if (alive.current) setBusy(false);
    }
  }

  return <dialog ref={dialog} className={`admin-dialog ${create ? "admin-drawer" : ""}`} aria-labelledby="admin-dialog-title" onCancel={(event) => { event.preventDefault(); close(); }}>
    <div className="admin-dialog-heading"><h2 id="admin-dialog-title">{created ? "账号已创建" : title}</h2><button type="button" className="admin-icon-button" aria-label="关闭对话框" title="关闭" disabled={busy} onClick={close}><X size={20} /></button></div>
    {created ? <div className="admin-created"><Check size={32} /><h3>{created.username}</h3><p>{created.account_type === "teacher" ? "教师" : "学生"}账号已可登录，请将初始登录信息交给使用者。</p><div className="admin-form-actions"><button className="secondary" onClick={() => { setCreated(null); setError(""); }}>继续创建</button><button className="primary" onClick={() => onView(created.id)}>查看账号</button></div></div> : <form onSubmit={submit} noValidate>
      <div className="admin-dialog-body">
        {create && <><p className="admin-muted">创建后可使用用户名和密码登录。</p><fieldset className="admin-type-choice"><legend>账号类型</legend>{[["teacher", "教师"], ["student", "学生"]].map(([value, label]) => <label key={value}><input type="radio" name="accountType" value={value} checked={accountType === value} onChange={() => setAccountType(value)} disabled={busy} /><span>{label}</span></label>)}</fieldset><p className="admin-field-hint">{accountType === "teacher" ? "教师账号用于批量批改与分层作业。" : "学生账号用于个人多页作业分析。"}</p><label className="admin-field">用户名<input name="username" autoFocus autoComplete="off" maxLength={64} value={username} disabled={busy} onChange={(event) => setUsername(event.target.value)} onBlur={() => setUsername((value) => value.trim().toLowerCase())} aria-invalid={field === "username"} aria-describedby={field === "username" ? "admin-dialog-error" : undefined} /></label><p className="admin-field-hint">3～64 位；字母、数字、点、下划线和短横线。</p></>}
        {(create || reset) && <><label className="admin-field">{reset ? "新密码" : "初始密码"}<span className="admin-password"><input name="password" type={visible ? "text" : "password"} autoComplete="new-password" maxLength={256} value={password} disabled={busy} onChange={(event) => setPassword(event.target.value)} aria-invalid={field === "password"} aria-describedby={field === "password" ? "admin-dialog-error" : undefined} /><button type="button" className="admin-icon-button" aria-label={visible ? "隐藏密码" : "显示密码"} title={visible ? "隐藏密码" : "显示密码"} onClick={() => setVisible(!visible)}>{visible ? <EyeOff size={18} /> : <Eye size={18} />}</button></span></label><p className="admin-field-hint">8～256 位。</p><label className="admin-field">确认{reset ? "新密码" : "初始密码"}<input name="confirmation" type={visible ? "text" : "password"} autoComplete="new-password" maxLength={256} value={confirmation} disabled={busy} onChange={(event) => setConfirmation(event.target.value)} aria-invalid={field === "confirmation"} aria-describedby={field === "confirmation" ? "admin-dialog-error" : undefined} /></label></>}
        {reset && <p className="admin-notice">重置后当前登录会话将失效，需使用新密码重新登录。{account.disabled ? "此操作会保留账号的停用状态。" : ""}</p>}
        {!create && !reset && <p className="admin-notice">{disable ? "该账号将无法登录，当前登录会话将失效。已开始的任务会继续处理，历史作业保留。" : "启用后可使用当前密码重新登录。"}</p>}
        {error && <p id="admin-dialog-error" className="admin-error" role="alert">{error}</p>}
      </div>
      <div className="admin-form-actions"><button type="button" className="secondary" disabled={busy} onClick={close}>取消</button><button className={disable ? "admin-danger" : "primary"} disabled={busy}>{busy && <LoaderCircle size={16} className="spin" />}{busy ? "正在提交…" : create ? "创建账号" : reset ? "重置密码" : disable ? "确认停用" : "确认启用"}</button></div>
    </form>}
  </dialog>;
}
