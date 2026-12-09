const h = globalThis.__BUJANG_SHARED__;
if (!h || !h["react/jsx-runtime"]) throw new Error("bujang extension: react/jsx-runtime is not shared by the app (load the extension from BujangApp)");
const a = h["react/jsx-runtime"];
a.default;
const b = globalThis.__BUJANG_SHARED__;
if (!b || !b.react) throw new Error("bujang extension: react is not shared by the app (load the extension from BujangApp)");
const _ = b.react, l = _.default, f = globalThis.__BUJANG_SHARED__;
if (!f || !f["@chakra-ui/react"]) throw new Error("bujang extension: @chakra-ui/react is not shared by the app (load the extension from BujangApp)");
const o = f["@chakra-ui/react"];
o.default;
var v = {
  color: void 0,
  size: void 0,
  className: void 0,
  style: void 0,
  attr: void 0
}, j = l.createContext && /* @__PURE__ */ l.createContext(v), S = ["attr", "size", "title"];
function P(e, t) {
  if (e == null) return {};
  var r, n, i = k(e, t);
  if (Object.getOwnPropertySymbols) {
    var s = Object.getOwnPropertySymbols(e);
    for (n = 0; n < s.length; n++) r = s[n], t.indexOf(r) === -1 && {}.propertyIsEnumerable.call(e, r) && (i[r] = e[r]);
  }
  return i;
}
function k(e, t) {
  if (e == null) return {};
  var r = {};
  for (var n in e) if ({}.hasOwnProperty.call(e, n)) {
    if (t.indexOf(n) !== -1) continue;
    r[n] = e[n];
  }
  return r;
}
function u() {
  return u = Object.assign ? Object.assign.bind() : function(e) {
    for (var t = 1; t < arguments.length; t++) {
      var r = arguments[t];
      for (var n in r) ({}).hasOwnProperty.call(r, n) && (e[n] = r[n]);
    }
    return e;
  }, u.apply(null, arguments);
}
function y(e, t) {
  var r = Object.keys(e);
  if (Object.getOwnPropertySymbols) {
    var n = Object.getOwnPropertySymbols(e);
    t && (n = n.filter(function(i) {
      return Object.getOwnPropertyDescriptor(e, i).enumerable;
    })), r.push.apply(r, n);
  }
  return r;
}
function d(e) {
  for (var t = 1; t < arguments.length; t++) {
    var r = arguments[t] != null ? arguments[t] : {};
    t % 2 ? y(Object(r), !0).forEach(function(n) {
      N(e, n, r[n]);
    }) : Object.getOwnPropertyDescriptors ? Object.defineProperties(e, Object.getOwnPropertyDescriptors(r)) : y(Object(r)).forEach(function(n) {
      Object.defineProperty(e, n, Object.getOwnPropertyDescriptor(r, n));
    });
  }
  return e;
}
function N(e, t, r) {
  return (t = A(t)) in e ? Object.defineProperty(e, t, { value: r, enumerable: !0, configurable: !0, writable: !0 }) : e[t] = r, e;
}
function A(e) {
  var t = T(e, "string");
  return typeof t == "symbol" ? t : t + "";
}
function T(e, t) {
  if (typeof e != "object" || !e) return e;
  var r = e[Symbol.toPrimitive];
  if (r !== void 0) {
    var n = r.call(e, t);
    if (typeof n != "object") return n;
    throw new TypeError("@@toPrimitive must return a primitive value.");
  }
  return (t === "string" ? String : Number)(e);
}
function w(e) {
  return e && e.map((t, r) => /* @__PURE__ */ l.createElement(t.tag, d({
    key: r
  }, t.attr), w(t.child)));
}
function B(e) {
  return (t) => /* @__PURE__ */ l.createElement(C, u({
    attr: d({}, e.attr)
  }, t), w(e.child));
}
function C(e) {
  var t = (r) => {
    var n = e.attr, i = e.size, s = e.title, E = P(e, S), x = i || r.size || "1em", c;
    return r.className && (c = r.className), e.className && (c = (c ? c + " " : "") + e.className), /* @__PURE__ */ l.createElement("svg", u({
      stroke: "currentColor",
      fill: "currentColor",
      strokeWidth: "0"
    }, r.attr, n, E, {
      className: c,
      style: d(d({
        color: e.color || r.color
      }, r.style), e.style),
      height: x,
      width: x,
      xmlns: "http://www.w3.org/2000/svg"
    }), s && /* @__PURE__ */ l.createElement("title", null, s), e.children);
  };
  return j !== void 0 ? /* @__PURE__ */ l.createElement(j.Consumer, null, (r) => t(r)) : t(v);
}
function D(e) {
  return B({ attr: { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: "2", strokeLinecap: "round", strokeLinejoin: "round" }, child: [{ tag: "path", attr: { d: "M10 2v7.527a2 2 0 0 1-.211.896L4.72 20.55a1 1 0 0 0 .9 1.45h12.76a1 1 0 0 0 .9-1.45l-5.069-10.127A2 2 0 0 1 14 9.527V2" }, child: [] }, { tag: "path", attr: { d: "M8.5 2h7" }, child: [] }, { tag: "path", attr: { d: "M7 16h10" }, child: [] }] })(e);
}
const g = globalThis.__BUJANG_SHARED__;
if (!g || !g["@tanstack/react-query"]) throw new Error("bujang extension: @tanstack/react-query is not shared by the app (load the extension from BujangApp)");
const O = g["@tanstack/react-query"];
O.default;
const m = globalThis.__BUJANG_SHARED__;
if (!m || !m["@milabench/bujang"]) throw new Error("bujang extension: @milabench/bujang is not shared by the app (load the extension from BujangApp)");
const p = m["@milabench/bujang"];
p.default;
const z = ({ block: e }) => /* @__PURE__ */ a.jsx(o.Text, { fontSize: "sm", whiteSpace: "pre-wrap", color: "var(--color-text)", children: e.text || "Empty note: edit it with the gear." }), L = ({ block: e, onChange: t, onClose: r }) => {
  const [n, i] = _.useState(e.text ?? "");
  return /* @__PURE__ */ a.jsxs(o.VStack, { align: "stretch", gap: 2, children: [
    /* @__PURE__ */ a.jsx(o.Textarea, { value: n, onChange: (s) => i(s.target.value), rows: 4, fontSize: "sm" }),
    /* @__PURE__ */ a.jsx(o.Button, { size: "xs", alignSelf: "flex-end", onClick: () => {
      t({ ...e, text: n }), r();
    }, children: "Done" })
  ] });
}, $ = ({ jobId: e }) => {
  const { data: t, error: r } = O.useQuery({ queryKey: ["example-ui-data", e], queryFn: () => p.getJobData(e) });
  return r ? /* @__PURE__ */ a.jsx(o.Text, { color: "var(--color-status-failed)", children: String(r.message) }) : /* @__PURE__ */ a.jsxs(o.VStack, { align: "stretch", gap: 1, p: 2, children: [
    ((t == null ? void 0 : t.files) ?? []).map((n) => /* @__PURE__ */ a.jsx(o.Text, { fontFamily: "mono", fontSize: "sm", children: n.path }, n.path)),
    t && !t.files.length && /* @__PURE__ */ a.jsx(o.Text, { color: "var(--color-text-muted)", children: "No data file." })
  ] });
}, H = ({ cluster: e }) => /* @__PURE__ */ a.jsx(o.Card.Root, { bg: "var(--color-bg-card)", borderWidth: "1px", borderColor: "var(--color-border)", p: 4, children: /* @__PURE__ */ a.jsxs(o.Text, { fontSize: "sm", color: "var(--color-text-muted)", children: [
  "Example card: submitting to ",
  /* @__PURE__ */ a.jsx("b", { children: e || "…" }),
  "."
] }) }), R = () => /* @__PURE__ */ a.jsxs(o.Box, { p: 6, children: [
  /* @__PURE__ */ a.jsx(o.Heading, { size: "lg", mb: 2, children: "Lab" }),
  /* @__PURE__ */ a.jsx(o.Text, { color: "var(--color-text-muted)", children: "A page added by the example-ui extension." })
] }), G = p.defineBujangExtension({
  name: "example-ui",
  blocks: [{ kind: "note", label: "Note", render: z, editor: L, create: () => ({ kind: "note", title: "Note", text: "" }) }],
  pages: [{ id: "lab", path: "/lab", element: /* @__PURE__ */ a.jsx(R, {}), nav: { label: "Lab", icon: D } }],
  jobTabs: [{ id: "files", label: "Data files", render: $ }],
  cards: [{ id: "cluster-hint", slot: "submit.left", render: H }],
  theme: {
    brand: { name: "bujang · example" },
    colors: { light: { "--color-primary": "#7c3aed", "--color-primary-hover": "#6d28d9" }, dark: { "--color-primary": "#a78bfa" } }
  }
});
export {
  G as default
};
