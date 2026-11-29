import { useEffect, useState } from "react";
import { Upload } from "lucide-react";
import PracticeUploadDialog from "./PracticeUploadDialog.jsx";

const LEVELS = { mastered: "已掌握", partial: "部分掌握", weak: "未掌握", unknown: "无法判断" };
const CHANGES = { up: "提升", same: "持平", down: "下降", none: "无对比" };

function rate(correct, known) {
  return known ? `${Math.round((correct / known) * 100)}%` : "—";
}

function suggestionText(student) {
  if (student.suggestion === "up") return `建议升至 ${student.suggested_tier} 层`;
  if (student.suggestion === "down") return `建议降至 ${student.suggested_tier} 层`;
  return "保持当前层级";
}

// Returned A/B/C practice and per-student knowledge-point mastery for one case.
export default function PracticePanel({ caseId, refreshKey }) {
  const [state, setState] = useState(null);
  const [error, setError] = useState("");
  const [dialog, setDialog] = useState(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError("");
    fetch(`/api/cases/${encodeURIComponent(caseId)}/practice`)
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || data.error || "练习回传信息读取失败。");
        if (!cancelled) setState(data);
      })
      .catch((cause) => { if (!cancelled) setError(cause.message); });
    return () => { cancelled = true; };
  }, [caseId, refreshKey, version]);

  const analysis = state?.analysis;
  return (
    <section className="panel practice-panel">
      <div className="panel-head">
        <div>
          <h2>练习回传 · 知识点掌握</h2>
          <p>按层导出练习卷发给学生，完成后上传，按学号对比原作业的掌握变化</p>
        </div>
        <button className="primary" disabled={!state?.eligible} title={state?.reason || "上传学生完成的分层练习"}
          onClick={() => setDialog({ jobId: null })}><Upload size={15} />上传练习</button>
      </div>
      <div className="panel-body">
        {error && <p className="upload-error" role="alert">{error}</p>}
        {state && !state.eligible && <p className="practice-note">{state.reason}</p>}
        {state?.jobs.length > 0 && (
          <ul className="practice-jobs" aria-label="回传记录">
            {state.jobs.map((job, index) => (
              <li key={job.id}>
                <span>第 {state.jobs.length - index} 次回传 · {job.counts.total} 张</span>
                <span className="valid">有效 {job.submission_counts.valid} 人</span>
                {job.submission_counts.needs_review > 0 && <span className="needs_review">待核查 {job.submission_counts.needs_review}</span>}
                {job.counts.failed > 0 && <span className="needs_review">失败 {job.counts.failed} 张</span>}
                <button className="text-button" onClick={() => setDialog({ jobId: job.id })}>查看</button>
              </li>
            ))}
          </ul>
        )}
        {state && !analysis && state.eligible && <p className="practice-note">尚未回传练习。各层下载练习卷后打印，学生在页眉填写学号。</p>}
        {analysis && <PracticeAnalysis analysis={analysis} />}
      </div>
      {dialog && (
        <PracticeUploadDialog caseId={caseId} jobId={dialog.jobId}
          onClose={() => setDialog(null)} onChanged={() => setVersion((value) => value + 1)} />
      )}
    </section>
  );
}

function PracticeAnalysis({ analysis }) {
  return (
    <>
      <div className="practice-summary">
        <strong>已回传 {analysis.returned_count} / {analysis.roster_count} 人</strong>
        <span>已掌握：正确率 ≥ {Math.round(analysis.thresholds.mastered * 100)}%；部分掌握：≥ {Math.round(analysis.thresholds.partial * 100)}%；变化以 {Math.round(analysis.thresholds.change * 100)} 个百分点为界</span>
      </div>
      {analysis.not_returned.length > 0 && (
        <details className="practice-details">
          <summary>未回传 {analysis.not_returned.length} 人</summary>
          <ul className="roster-ids">{analysis.not_returned.map((id) => <li key={id}>{id}</li>)}</ul>
        </details>
      )}
      {analysis.issues.length > 0 && (
        <details className="practice-details warn">
          <summary>待核查 {analysis.issues.length} 份，暂不计入</summary>
          <ul>{analysis.issues.map((issue, index) => <li key={index}><b>{issue.student_id || "未识别学号"}</b>{issue.reason}</li>)}</ul>
        </details>
      )}
      <h3 className="practice-subhead">班级知识点</h3>
      <ul className="practice-points">
        {analysis.knowledge_points.map((point) => (
          <li key={point.knowledge_point}>
            <b>{point.knowledge_point}</b>
            <span>掌握 {point.levels.mastered} · 部分 {point.levels.partial} · {point.levels.weak ? <em>未掌握 {point.levels.weak}</em> : "未掌握 0"}</span>
            <span>提升 {point.changes.up} · 持平 {point.changes.same} · 下降 {point.changes.down}</span>
            {point.weak_students.length > 0 && <small>未掌握：{point.weak_students.join("、")}</small>}
          </li>
        ))}
      </ul>
      <h3 className="practice-subhead">学生掌握情况</h3>
      <p className="practice-note">各层难度不同，变化反映学生在所做层级上的表现，不宜跨层直接比较。</p>
      <ul className="practice-students">
        {analysis.students.map((student) => (
          <li key={student.student_id}>
            <details>
              <summary>
                <b>{student.student_id}</b>
                <span>{student.tier} 层{student.in_roster ? "" : " · 不在原名单"}</span>
                <span>练习 {student.accuracy == null ? "—" : `${Math.round(student.accuracy * 100)}%`}</span>
                <span>原作业 {student.baseline_accuracy == null ? "—" : `${Math.round(student.baseline_accuracy * 100)}%`}</span>
                <span className={`practice-suggestion ${student.suggestion}`}>{suggestionText(student)}</span>
              </summary>
              <table className="practice-points-table">
                <thead><tr><th>知识点</th><th>练习</th><th>原作业</th><th>掌握</th><th>变化</th></tr></thead>
                <tbody>
                  {student.knowledge_points.map((row) => (
                    <tr key={row.knowledge_point}>
                      <td>{row.knowledge_point}</td>
                      <td>{row.correct}/{row.known} · {rate(row.correct, row.known)}</td>
                      <td>{row.baseline ? `${row.baseline.correct}/${row.baseline.known} · ${rate(row.baseline.correct, row.baseline.known)}` : "—"}</td>
                      <td className={`level ${row.level}`}>{LEVELS[row.level]}</td>
                      <td className={`change ${row.change}`}>{CHANGES[row.change]}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          </li>
        ))}
      </ul>
    </>
  );
}
