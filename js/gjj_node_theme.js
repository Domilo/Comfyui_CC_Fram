import { app } from "/scripts/app.js";

// CC Fram · 极简节点界面主题
const THEME = {
  name: "Comfy.CCFram.CleanTheme",
  header: "#20242A",
  panel: "#16191D",
  outline: "#363C45",
  text: "#E8EAED",
};

const STYLE_ID = "cc-fram-clean-style";
const CSS = `
  /* CC Fram 干净简洁的 DOM 覆盖层样式 */
  .cc-fram-node .node-title { font-weight: 500; letter-spacing: .01em; }
`;

function isOurNode(node, nodeData) {
  const cat = String(node?.category || nodeData?.category || "");
  const cls = String(node?.comfyClass || nodeData?.name || "");
  return cat.startsWith("CC Fram") || cat.startsWith("GJJ") ||
         cls.startsWith("GJJ_") || cls.startsWith("CCF_");
}

function cleanTitle(title) {
  return String(title || "")
    .replace(/[\u{1F000}-\u{1FAFF}\u2600-\u27BF\uFE0F\u200D]/gu, "")
    .replace(/\s+/g, " ")
    .replace(/^GJJ\s*·\s*/i, "CC · ")
    .replace(/^CC\s*Fram\s*·\s*/i, "CC · ")
    .trim();
}

function applyTheme(node) {
  const userTheme = node?.properties?.["gjj_color_theme"];
  if (userTheme && typeof userTheme === "object") return;
  node.color = THEME.header;
  node.bgcolor = THEME.panel;
  node.boxcolor = THEME.outline;
  node.fgcolor = THEME.text;
  if (node.title) {
    const cleaned = cleanTitle(node.title);
    if (cleaned !== node.title) node.title = cleaned;
  }
}

function injectStyle() {
  if (document.getElementById(STYLE_ID)) return;
  const el = document.createElement("style");
  el.id = STYLE_ID;
  el.textContent = CSS;
  document.head.appendChild(el);
}

app.registerExtension({
  name: THEME.name,
  async init() { injectStyle(); },
  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (!isOurNode(null, nodeData)) return;
    if (nodeData?.title) nodeData.title = cleanTitle(nodeData.title);
    if (nodeData?.category) nodeData.category = String(nodeData.category)
      .split("/")
      .map(p => p.replace(/[\u{1F000}-\u{1FAFF}\u2600-\u27BF\uFE0F\u200D]/gu, "").trim())
      .filter(Boolean)
      .join("/");
    const orig = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function (...args) {
      const res = orig?.apply(this, args);
      applyTheme(this);
      return res;
    };
  },
  async nodeCreated(node) {
    if (isOurNode(node)) applyTheme(node);
  },
});
