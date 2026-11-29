import { mathMarkup } from "./math.js";

const TIERS = {
  A: { title: "A 层", subtitle: "学有余力", tone: "violet" },
  B: { title: "B 层", subtitle: "中等水平", tone: "blue" },
  C: { title: "C 层", subtitle: "基础薄弱", tone: "orange" },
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
  return `${String.fromCharCode(65 + index)}. ${String(option).trim().replace(/^[A-H][.．、:：)]\s*/i, "")}`;
}

function questionMarkup(question, includeAnswers) {
  const options = question.question_type === "选择题" && Array.isArray(question.options)
    ? question.options.filter(Boolean)
    : [];
  return `<li class="export-question"><div class="export-kind">${esc(question.question_type || "题目")} · ${esc(question.knowledge_point || "综合")}</div><div class="export-content">${mathMarkup(questionText(question))}</div>${options.length ? `<ul class="export-options">${options.map((option, index) => `<li>${mathMarkup(optionLabel(option, index))}</li>`).join("")}</ul>` : ""}${question.illustration_url ? `<div class="export-illustration"><img src="${esc(question.illustration_url)}" alt="题目情境插图"></div>` : ""}${includeAnswers ? `<div class="export-answer"><b>答案：</b>${mathMarkup(question.answer || "未提供")}<br><b>解析：</b>${mathMarkup(question.analysis || "未提供")}</div>` : ""}</li>`;
}

function rosterMarkup(tier) {
  if (tier?.student_count == null) return "";
  const ids = tier.student_ids || [];
  const anonymous = tier.student_count - ids.length;
  const names = [...ids.map(esc), ...(anonymous > 0 ? [`另 ${anonymous} 人未识别学号`] : [])].join("、");
  return `<p class="export-roster">本层学生 ${tier.student_count} 人${names ? `：${names}` : ""}</p>`;
}

// `practiceTier` renders one tier as a returnable practice sheet; the server
// prints the student-ID field, tier and page number in every page header.
function buildExportHtml(report, includeAnswers, student = false, practiceTier = null) {
  const info = report?.class_info || {};
  const title = practiceTier
    ? `${info.class_name || "分层作业"} · ${TIERS[practiceTier].title}练习`
    : (student ? info.homework_topic : info.class_name) || "分层作业";
  const kind = practiceTier ? "练习卷 · 请在每页页眉填写学号" : student ? (includeAnswers ? "答案解析版 · 含答案与解析" : "练习版 · 不含答案与解析") : includeAnswers
    ? "教师版 · 含答案与解析"
    : "学生版 · 不含答案与解析";
  const pending = student || practiceTier ? 0 : Object.keys(TIERS).flatMap((tier) => getQuestions(report, tier)).filter((q) => !q.approved).length;
  const sections = (practiceTier ? [practiceTier] : Object.keys(TIERS))
    .map((tier) => {
      const questions = getQuestions(report, tier);
      if (!questions.length) return "";
      // Only the teacher version names students; the student sheet stays anonymous.
      const roster = !student && includeAnswers ? rosterMarkup(report?.student_tier_list?.[tier]) : "";
      return `<section class="export-tier"><h2>${esc(TIERS[tier].title)} · ${esc(TIERS[tier].subtitle)} <span>${questions.length} 题</span></h2>${roster}<ol>${questions.map((question) => questionMarkup(question, includeAnswers)).join("")}</ol></section>`;
    })
    .join("");
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)} · ${kind}</title><style>
    @page{margin:14mm}*{box-sizing:border-box}body{font-family:"Noto Sans SC","PingFang SC",Arial,sans-serif;max-width:780px;margin:30px auto;padding:0 20px;line-height:1.75;color:#17212b;background:#fff}h1{font-family:Georgia,"Noto Serif SC",serif;font-size:25px;border-bottom:2px solid #5b4bc4;padding-bottom:12px;margin:0 0 8px}h2{font-size:17px;color:#4b3aa8;border-bottom:1px solid #dce0ea;padding-bottom:7px;margin:30px 0 12px}h2 span{font-size:12px;color:#687580;font-weight:400;margin-left:7px}.export-meta{color:#687580;font-size:13px;margin:0 0 22px}.export-question{margin:0 0 18px;break-inside:avoid}.export-kind{font-size:12px;color:#687580;margin-bottom:2px}.export-content{font-size:14px;white-space:pre-wrap}.export-options{list-style:none;padding:0 0 0 17px;margin:5px 0;color:#4e5962;font-size:13px}.export-illustration{width:min(100%,240px);height:150px;margin:9px 0;display:flex;align-items:center;justify-content:flex-start;overflow:hidden;border:1px solid #e4e7ee;border-radius:8px;background:#fcfcfd}.export-illustration img{display:block;max-width:100%;max-height:100%;width:auto;height:auto;object-fit:contain}.export-answer{margin:8px 0;padding:8px 11px;background:#eef8f4;border-left:3px solid #4e9b84;font-size:13px}.export-tier{break-inside:auto}.export-roster{margin:-4px 0 14px;color:#4e5962;font-size:12px;overflow-wrap:anywhere}@media print{body{margin:0;max-width:none;padding:0}.export-illustration{max-width:58mm;height:35mm}.export-question{break-inside:avoid}}
    @page{size:A4;margin:14mm}body{font-family:"Noto Sans CJK SC","Noto Sans SC","PingFang SC",Arial,sans-serif;overflow-wrap:anywhere}h1{font-family:"Noto Serif CJK SC","Noto Serif SC","Songti SC",serif}h2{break-after:avoid}.export-question{orphans:3;widows:3}math{font-family:"STIX Two Math","STIX Math",math}${practiceTier ? "@page{margin:22mm 14mm 16mm}" : ""}
  </style></head><body><h1>${esc(title)}</h1><p class="export-meta">${esc(info.subject || "数学")} · ${esc(info.grade || "小学")} · ${esc(info.homework_topic || "本次作业")}<br>${kind}${pending ? `<br>审核草稿 · ${pending} 道题待审核` : ""}</p>${sections || "<p>暂无题目</p>"}</body></html>`;
}

async function downloadReport(caseId, report, includeAnswers, student = false, practiceTier = null) {
  const html = buildExportHtml(report, includeAnswers, student, practiceTier);
  const info = report?.class_info || {};
  const base = student ? "/api/student/homework" : "/api/cases";
  const response = await fetch(`${base}/${encodeURIComponent(caseId)}/pdf`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ html, include_answers: includeAnswers, ...(practiceTier ? { tier: practiceTier } : {}) }),
  });
  if (!response.ok) await apiError(response, "PDF 生成失败，请重试。");
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  const title = (student ? info.homework_topic : info.class_name) || "分层作业";
  const kind = practiceTier ? `${practiceTier}层练习卷` : student ? (includeAnswers ? "答案解析版" : "练习版") : (includeAnswers ? "教师版" : "学生版");
  anchor.download = `${title}-${kind}.pdf`;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export { TIERS, apiError, questionText, getQuestions, optionLabel, buildExportHtml, downloadReport };
