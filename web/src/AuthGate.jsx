import React, { useCallback, useEffect, useState } from "react";
import { BookOpenCheck, LogIn, LoaderCircle, LogOut } from "lucide-react";

const path = window.location.pathname.replace(/\/$/, "");
const expectedType = path === "/admin" || path.startsWith("/admin/") ? "admin" : path === "/student" ? "student" : "teacher";
const loginTitle = { teacher: "教师工作台登录", student: "学生作业本登录", admin: "管理后台登录" };

async function readJson(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.detail || "请求失败，请稍后重试。");
  return data;
}

export default function AuthGate({ children }) {
  const [state, setState] = useState("loading");
  const [user, setUser] = useState(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const onAuthExpired = useCallback(() => { setUser(null); setPassword(""); setState("login"); }, []);

  useEffect(() => {
    fetch("/api/auth/me").then(async (response) => {
      if (response.status === 401) { setState("login"); return; }
      const data = await readJson(response);
      setUser(data.user); setState(data.user.account_type === expectedType ? "ready" : "wrong-type");
    }).catch((cause) => { setError(cause.message); setState("login"); });
  }, []);

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setError("");
    try {
      const data = await readJson(await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username, password }) }));
      setUser(data.user); setPassword(""); setState(data.user.account_type === expectedType ? "ready" : "wrong-type");
    } catch (cause) { setError(cause.message); }
    finally { setBusy(false); }
  }

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    setUser(null); setState("login");
  }

  if (state === "loading") return <div className="auth-screen"><LoaderCircle className="spin" size={26} /><span>正在验证登录状态</span></div>;
  if (state === "ready") return React.cloneElement(children, { currentUser: user, onLogout: logout, onAuthExpired });
  if (state === "wrong-type") return <div className="auth-screen"><div className="auth-panel"><BookOpenCheck size={30} /><h1>账号类型不匹配</h1><p>当前账号不能访问此工作区，请退出后使用对应账号登录。</p><button className="secondary auth-submit" onClick={logout}><LogOut size={16} />退出当前账号</button></div></div>;
  return <div className="auth-screen"><form className="auth-panel" onSubmit={submit}><div className="auth-mark"><BookOpenCheck size={24} /></div><h1>错题分层作业</h1><p>{loginTitle[expectedType]}</p><label>用户名<input autoComplete="username" value={username} onChange={(event) => setUsername(event.target.value)} required /></label><label>密码<input type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} required /></label>{error && <div className="auth-error" role="alert">{error}</div>}<button className="primary auth-submit" disabled={busy}>{busy ? <LoaderCircle className="spin" size={16} /> : <LogIn size={16} />}登录</button></form></div>;
}
