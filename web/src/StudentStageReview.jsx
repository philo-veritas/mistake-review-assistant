import { useRef, useState } from "react";
import { ChevronDown, ChevronRight, LoaderCircle, Target } from "lucide-react";
import MathText from "./StudentMathText.jsx";
import "./student-stage-review.css";

const API = "/api/student/stage-review";
const OUTCOMES = { correct: "正确", wrong: "错误", unanswered: "未作答", unreadable: "未判读" };
const percentage = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });
const submittedOn = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric", timeZone: "Asia/Shanghai" });

function EvidenceLinks({ references, titles, openWork }) {
  return <ul className="student-stage-evidence">
    {references.map(({ work_id, question_number }) => <li key={`${work_id}:${question_number}`}>
      <button type="button" className="student-stage-link" onClick={() => openWork(work_id, question_number)}>
        <span>{titles.get(work_id)} · 第 {question_number} 题</span><ChevronRight size={15} />
      </button>
    </li>)}
  </ul>;
}

function Statistics({ review, openWork, generating, generationError, onGenerate }) {
  const { statistics, homework } = review.summary;
  const { counts, accuracy, total_questions, gradable, recurring, can_diagnose } = statistics;
  const titles = new Map(homework.map((item) => [item.id, item.title]));
  const findings = review.diagnosis?.findings;
  return <>
    <section className="student-stage-section" aria-labelledby="student-stage-statistics">
      <div className="student-stage-heading">
        <h2 id="student-stage-statistics">作业表现</h2>
        <p>{homework.length} 份有效作业 · {total_questions} 道原题</p>
      </div>
      <div className="student-stage-overview">
        <div className="student-stage-accuracy">
          <span>正确率</span><strong>{percentage.format(accuracy)}</strong><small>{gradable} 道可判读题，含未作答</small>
        </div>
        <div className="student-stage-breakdown">
          <div className="student-stage-answer-bar" aria-hidden="true">
            {Object.keys(OUTCOMES).filter((key) => counts[key]).map((key) => <span key={key} className={key} style={{ flex: counts[key] }} />)}
          </div>
          <ul className="student-stage-key">
            {Object.entries(OUTCOMES).map(([key, label]) => <li key={key}>
              <span className={key} aria-hidden="true" />{label} <strong>{counts[key]}</strong>
            </li>)}
          </ul>
        </div>
      </div>
    </section>
    <section className="student-stage-diagnosis" aria-labelledby="student-stage-ai" aria-busy={generating}>
      <div className="student-stage-diagnosis-head">
        <span className="student-stage-mark"><Target size={19} /></span>
        <div>
          <h2 id="student-stage-ai">AI 阶段诊断</h2>
          {!findings && <p>{can_diagnose
            ? "结合多份作业的错题，找出反复出现的错法和下一步练习。"
            : "至少两份作业出现错题时，AI 才能对照分析。"}
          </p>}
        </div>
        {can_diagnose && !findings && <button type="button" className="secondary" disabled={generating} onClick={onGenerate}>
          {generating && <LoaderCircle size={16} className="spin" />}
          {generating ? "正在生成 AI 复盘" : generationError ? "重试 AI 复盘" : "生成 AI 复盘"}
        </button>}
      </div>
      {generationError && <p className="student-stage-error" role="alert">{generationError}</p>}
      {findings?.length === 0 && <p className="student-stage-no-finding">错因待确认。现有错题证据不足以判断共同错法。</p>}
      {findings?.length > 0 && <ul className="student-stage-findings">
        {findings.map((finding, index) => <li key={index}>
          {finding.reason_status === "uncertain" && <span className="student-stage-uncertain">错因待确认</span>}
          <p><MathText>{finding.observation}</MathText></p>
          <p><strong>建议练习</strong>　<MathText>{finding.next_step}</MathText></p>
          <EvidenceLinks references={finding.references} titles={titles} openWork={openWork} />
        </li>)}
      </ul>}
    </section>
    <section className="student-stage-section" aria-labelledby="student-stage-topics">
      <div className="student-stage-heading">
        <h2 id="student-stage-topics">反复出错的知识点</h2><p>在至少 2 份不同作业中出错</p>
      </div>
      {recurring.length ? <div className="student-stage-topics">
        {recurring.map((item) => <details key={item.knowledge_point}>
          <summary>
            <strong>{item.knowledge_point}</strong>
            <span>{item.work_count} 份作业 · {item.references.length} 道错题</span>
            <span className="student-stage-toggle">
              <span className="expand">查看错题</span><span className="collapse">收起错题</span><ChevronDown size={16} />
            </span>
          </summary>
          <EvidenceLinks references={item.references} titles={titles} openWork={openWork} />
        </details>)}
      </div> : <p className="student-stage-note">这段时间还没有反复出错的知识点。</p>}
    </section>
  </>;
}

export default function StudentStageReview({ active, grades, subjects, defaults, openWork }) {
  const [filters, setFilters] = useState({ grade: defaults.grade, subject: defaults.subject, from: "", to: "" });
  const [review, setReview] = useState(null);
  const [pending, setPending] = useState("");
  const [rangeError, setRangeError] = useState("");
  const [generationError, setGenerationError] = useState("");
  const busy = useRef(false);
  const startDate = useRef(null);
  const endDate = useRef(null);
  const summary = review?.summary;

  function changeFilter(event) {
    const { name, value } = event.target;
    setFilters((current) => ({ ...current, [name]: value }));
    setRangeError("");
  }

  async function requestReview(scope, generate) {
    if (busy.current) return;
    busy.current = true;
    setPending(generate ? "generate" : "summary");
    setRangeError("");
    setGenerationError("");
    if (!generate) setReview(null);
    try {
      const response = await fetch(`${API}?${new URLSearchParams(scope)}`, generate
        ? { method: "POST", headers: { "X-Requested-With": "student-stage-review" } } : {});
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请检查所选年级、学科和日期。");
      setReview(generate ? { scope, ...data } : { scope, summary: data });
    } catch (error) {
      const message = error instanceof TypeError || error instanceof SyntaxError ? "服务暂时不可用，请稍后重试。" : error.message;
      if (generate) setGenerationError(message);
      else setRangeError(message);
    } finally {
      busy.current = false;
      setPending("");
    }
  }

  function submit(event) {
    event.preventDefault();
    if (filters.from > filters.to) {
      setRangeError("结束日期应与开始日期相同或更晚。");
      endDate.current.focus();
      return;
    }
    requestReview(filters, false);
  }

  return <div className="student-layout student-stage" hidden={!active}>
    <main className="student-main">
      <header className="student-page-heading">
        <div><h1>阶段复盘</h1><p>选择一段时间，看看哪些错题值得再做一遍。</p></div>
      </header>
      <form className="student-stage-filter" aria-label="复盘范围" aria-describedby="student-stage-scope" onSubmit={submit}>
        <fieldset className="student-fields" disabled={Boolean(pending)}>
          <label>年级<select name="grade" value={filters.grade} onChange={changeFilter}>
            {grades.map((grade) => <option key={grade}>{grade}</option>)}
          </select></label>
          <label>学科<select name="subject" value={filters.subject} onChange={changeFilter}>
            {subjects.map((subject) => <option key={subject}>{subject}</option>)}
          </select></label>
          <label>开始日期<input name="from" type="date" value={filters.from} ref={startDate} onChange={changeFilter} required /></label>
          <label>结束日期<input name="to" type="date" value={filters.to} ref={endDate} onChange={changeFilter} required /></label>
          <button className="primary" type="submit">{pending === "summary" ? "正在读取" : "查看复盘"}</button>
        </fieldset>
        <p className="student-stage-note" id="student-stage-scope">按作业提交日期统计（UTC+8），至少需要 3 份有效作业。</p>
        {rangeError && <p className="student-stage-error" role="alert">{rangeError}</p>}
      </form>
      <div role="status" className="student-stage-sr">
        {pending === "summary" ? "正在读取作业" : pending === "generate" ? "正在生成 AI 复盘"
          : review?.diagnosis ? "AI 复盘已生成" : summary ? `已找到 ${summary.homework.length} 份有效作业` : ""}
      </div>
      {summary && <p className="student-stage-period">
        {review.scope.grade} · {review.scope.subject} · {review.scope.from} 至 {review.scope.to}
      </p>}
      {summary && !summary.statistics && <section className="student-stage-gate" aria-labelledby="student-stage-gate-title">
        <h2 id="student-stage-gate-title">还差 {summary.minimum - summary.homework.length} 份有效作业</h2>
        <div className="student-stage-progress" aria-hidden="true">
          {Array.from({ length: summary.minimum }, (_, index) => <span key={index} className={index < summary.homework.length ? "filled" : ""} />)}
        </div>
        <p>所选日期内有 {summary.homework.length} 份有效作业。满 {summary.minimum} 份即可查看阶段复盘。</p>
        <button type="button" className="secondary" onClick={() => startDate.current.focus()}>调整日期</button>
      </section>}
      {summary?.statistics && <Statistics review={review} openWork={openWork} generating={pending === "generate"}
        generationError={generationError} onGenerate={() => requestReview(review.scope, true)} />}
    </main>
    {summary && <aside className="student-history" aria-label="范围内作业">
      <div className="student-section-heading"><h2>范围内作业</h2><span>{summary.homework.length} 份</span></div>
      {summary.homework.length === 0 ? <p>这段时间没有有效作业。</p> : <ul className="student-stage-records">
        {summary.homework.map((item) => <li key={item.id}>
          <button type="button" onClick={() => openWork(item.id)}>
            <strong>{item.title}</strong>
            <small>{submittedOn.format(new Date(item.created_at))} · {item.question_count} 道原题</small>
            <ChevronRight size={15} />
          </button>
        </li>)}
      </ul>}
    </aside>}
  </div>;
}
