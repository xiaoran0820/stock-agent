// Markdown 渲染。模型的回复（以及它转述的新闻内容）不可信，所以一律：
// marked 解析 -> DOMPurify 白名单清洗 -> 以 DOM 片段插入；链接只允许 http(s)，图片不渲染。

const ALLOWED_TAGS = ["p", "br", "strong", "em", "b", "i", "del", "s", "code", "pre", "blockquote", "hr",
  "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tr", "th", "td", "a", "span"];

let hooked = false;

export function renderMarkdown(text) {
  const { marked, DOMPurify } = window;
  const holder = document.createElement("div");
  holder.className = "md";
  if (!marked || !DOMPurify) {
    holder.textContent = text;       // 渲染库没加载上：退回纯文本，仍然安全
    holder.style.whiteSpace = "pre-wrap";
    return holder;
  }
  if (!hooked) {
    DOMPurify.addHook("afterSanitizeAttributes", (node) => {
      if (node.tagName === "A") {
        node.setAttribute("target", "_blank");
        node.setAttribute("rel", "noopener noreferrer nofollow");
      }
    });
    hooked = true;
  }
  const html = marked.parse(String(text || ""), { gfm: true, breaks: true, async: false });
  const fragment = DOMPurify.sanitize(html, {
    ALLOWED_TAGS, ALLOWED_ATTR: ["href", "title", "align"],
    ALLOWED_URI_REGEXP: /^https?:\/\//i, RETURN_DOM_FRAGMENT: true,
  });
  holder.append(fragment);
  for (const table of holder.querySelectorAll("table")) {      // 宽表格在手机上横向滚动
    const wrap = document.createElement("div");
    wrap.className = "table-wrap";
    table.replaceWith(wrap);
    wrap.append(table);
  }
  return holder;
}
