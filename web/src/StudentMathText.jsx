import { mathMarkup } from "./math.js";

export default function StudentMathText({ children }) {
  return <span className="student-math" dangerouslySetInnerHTML={{ __html: mathMarkup(children) }} />;
}
