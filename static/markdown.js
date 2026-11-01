// Markdown to HTML for agent replies. Everything is escaped first, so a reply
// can't inject markup; only http(s) links become anchors.

const MD_BLOCK = /^(\s*```|#{1,6}\s|>|\s*([-*+]|\d+\.)\s|(---+|\*\*\*+|___+)\s*$)/;
const MD_TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/;
const MD_LIST_ITEM = /^(\s*)([-*+]|\d+\.)\s+(.*)$/;
// [label](url), or a bare url. This runs on escaped text, so a bare url may
// hold &amp; but ends at any other entity (&quot; &gt;), and not on trailing
// punctuation or a closing bracket.
const MD_LINK = /\[([^\]]+)\]\((https?:\/\/[^\s)\0]+)\)|(?<![\w/"=])(https?:\/\/(?:[^\s<*&\0]|&amp;)*(?:[^\s<*&\0.,;:!?)\]]|&amp;))/g;

function mdInline(text) {
  // Generated markup is held aside as \0n\0 so the emphasis passes below can't
  // rewrite it (an underscore in a url, or _blank, is not italics).
  const held = [];
  const hold = (html) => { held.push(html); return `\0${held.length - 1}\0`; };
  const open = (href) => `<a href="${href}" target="_blank" rel="noopener">`;
  return esc(text)
    .replace(/`([^`]+)`/g, (_, c) => hold(`<code>${c}</code>`))
    .replace(MD_LINK, (_, label, href, bare) => (bare ? hold(`${open(bare)}${bare}</a>`) : `${hold(open(href))}${label}${hold("</a>")}`))
    .replace(/\*\*(?=\S)(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(?<![\w*])\*(?=[^\s*])(.+?)(?<=\S)\*(?![\w*])/g, "<em>$1</em>")
    .replace(/(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)/g, "<em>$1</em>")
    .replace(/~~(.+?)~~/g, "<del>$1</del>")
    .replace(/\0(\d+)\0/g, (_, i) => held[i]);
}

function mdCells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

// Reads the list starting at lines[start]; returns [html, next line index].
function mdList(lines, start) {
  const indent = lines[start].match(MD_LIST_ITEM)[1].length;
  const ordered = (m) => /\d/.test(m[2]);
  const isOrdered = ordered(lines[start].match(MD_LIST_ITEM));
  const tag = isOrdered ? "ol" : "ul";
  let html = "";
  let i = start;
  while (i < lines.length) {
    const m = lines[i].match(MD_LIST_ITEM);
    if (!m || m[1].length < indent || (m[1].length === indent && ordered(m) !== isOrdered)) break;
    if (m[1].length > indent) {
      const [nested, next] = mdList(lines, i);
      html = html.replace(/<\/li>$/, nested + "</li>");
      i = next;
      continue;
    }
    html += `<li>${mdInline(m[3])}</li>`;
    i++;
    // A blank line between items keeps the same list going.
    if (lines[i] !== undefined && !lines[i].trim() && lines[i + 1]?.match(MD_LIST_ITEM)?.[1].length >= indent) i++;
  }
  return [`<${tag}>${html}</${tag}>`, i];
}

function renderMarkdown(text) {
  const lines = String(text ?? "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    const fence = line.match(/^\s*```/);
    if (fence) {
      const body = [];
      for (i++; i < lines.length && !/^\s*```\s*$/.test(lines[i]); i++) body.push(lines[i]);
      i++;
      out.push(`<pre><code>${esc(body.join("\n"))}</code></pre>`);
      continue;
    }
    const head = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (head) { out.push(`<h${head[1].length}>${mdInline(head[2])}</h${head[1].length}>`); i++; continue; }
    if (/^(---+|\*\*\*+|___+)\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
    if (line.includes("|") && MD_TABLE_RULE.test(lines[i + 1] || "")) {
      const headers = mdCells(line).map((c) => `<th>${mdInline(c)}</th>`).join("");
      const rows = [];
      for (i += 2; i < lines.length && lines[i].includes("|"); i++) rows.push(`<tr>${mdCells(lines[i]).map((c) => `<td>${mdInline(c)}</td>`).join("")}</tr>`);
      out.push(`<div class="md-table"><table><thead><tr>${headers}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
      continue;
    }
    if (line.startsWith(">")) {
      const body = [];
      for (; i < lines.length && lines[i].startsWith(">"); i++) body.push(lines[i].replace(/^>\s?/, ""));
      out.push(`<blockquote>${renderMarkdown(body.join("\n"))}</blockquote>`);
      continue;
    }
    if (MD_LIST_ITEM.test(line)) {
      const [html, next] = mdList(lines, i);
      out.push(html);
      i = next;
      continue;
    }
    const para = [];
    for (; i < lines.length && lines[i].trim() && !MD_BLOCK.test(lines[i]) && !(lines[i].includes("|") && MD_TABLE_RULE.test(lines[i + 1] || "")); i++) para.push(mdInline(lines[i]));
    if (!para.length) { para.push(mdInline(lines[i])); i++; } // a stray block marker: don't stall on it
    out.push(`<p>${para.join("<br>")}</p>`);
  }
  return out.join("");
}
