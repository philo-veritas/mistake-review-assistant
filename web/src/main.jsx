import React, { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import AuthGate from "./AuthGate.jsx";
import HomePage from "./HomePage.jsx";

const path = window.location.pathname.replace(/\/$/, "");
const Page = path === ""
  ? HomePage
  : path === "/student"
  ? lazy(() => import("./StudentApp.jsx"))
  : path === "/admin" || path.startsWith("/admin/")
  ? lazy(() => import("./AdminApp.jsx"))
  : lazy(() => import("./App.jsx"));

createRoot(document.getElementById("root")).render(
  <Suspense fallback={<p role="status" className="page-loading">正在打开作业工作区……</p>}>{path === "" ? <Page /> : <AuthGate><Page /></AuthGate>}</Suspense>,
);
