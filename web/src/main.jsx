import React, { lazy, Suspense } from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";

const Page = window.location.pathname.replace(/\/$/, "") === "/student"
  ? lazy(() => import("./StudentApp.jsx"))
  : lazy(() => import("./App.jsx"));

createRoot(document.getElementById("root")).render(
  <Suspense fallback={<p role="status" className="page-loading">正在打开作业工作区……</p>}><Page /></Suspense>,
);
