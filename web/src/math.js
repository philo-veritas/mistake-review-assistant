import katex from "katex";

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

// Native MathML keeps downloaded worksheets independent of hosted font files.
export function mathMarkup(value) {
  const source = String(value ?? "");
  const expression =
    /\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$([^\n$]+?)\$/g;
  let result = "";
  let cursor = 0;
  for (const match of source.matchAll(expression)) {
    result += escapeHtml(source.slice(cursor, match.index));
    try {
      result += katex.renderToString(
        match[1] ?? match[2] ?? match[3] ?? match[4],
        {
          output: "mathml",
          displayMode: Boolean(match[1] || match[2]),
          throwOnError: true,
          trust: false,
        },
      );
    } catch {
      result += escapeHtml(match[0]);
    }
    cursor = match.index + match[0].length;
  }
  return result + escapeHtml(source.slice(cursor));
}
