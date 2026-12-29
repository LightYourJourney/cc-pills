// 非数字、负数、NaN 一律按「没有」——字段缺失就整段隐藏（与主栏同一原则）
function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null
}

// 与主栏一致，四舍五入到 1000B 的计数不参与显示或速率采样。
function tokenCount(v: unknown): number | null {
  const n = num(v)
  return n !== null && n < 999_950_000_000 ? n : null
}

// 换行 / 制表折成一个空格，再剔除 C0/C1 控制字符（含 ESC \x1b）：AgentRow 的 body 会解析
// ANSI，不能透传外部转义。口径与 bash 面板的 clean 相同（连续空格、NBSP 等原样保留）。
// 引擎还会拒收 body 里的 U+10EEEE（图像占位符）、孤立代理项与 kitty 变音符（行首，或紧跟
// U+2800 之后的组合变音符）——next(改写) 一报错整行自定义渲染就丢了，所以在这里先剔掉。
// 只有 U+2800 会让后面的 kitty 变音符被当图像占位符编码，换成普通空格就不再触发。
function oneLine(v: unknown): string {
  return typeof v === 'string'
    ? v.replace(/[\r\n\t\u2028\u2029]+/g, ' ')
        .replace(/[\x00-\x1f\x7f-\x9f]/g, '')
        // \p{Cs} 只命中孤立代理项：u 模式下成对代理项已是一个码点（正常 emoji 原样保留）
        .replace(/[\u{10eeee}\p{Cs}]/gu, '')
        // U+2800 换成普通空格：只有它会让紧跟其后的 kitty 变音符被引擎当图像占位符编码拒收，
        // 换成空格就不再触发；组合变音符（U+0301 等）、天城文 / 泰文元音、VS16 原样保留
        .replace(/\u2800/g, ' ')
        // 行首的组合变音符没有基字符，引擎按 kitty 变音符拒收；顺带保留原有的行首空格剔除
        .replace(/^[ \p{M}]+/u, '')
        .replace(/ +$/, '')
    : ''
}

const LIVE = new Set(['pending', 'running', 'waiting'])

// 宿主属性只在这里解码。保留原始 id 作键，显示文本与计数各自做类型检查。
type AgentFields = {
  id?: unknown
  parentId?: unknown
  status?: unknown
  tokenCount?: unknown
  contextWindowSize?: unknown
  startTime?: unknown
  model?: unknown
  effort?: unknown
  label?: unknown
  description?: unknown
  columns?: unknown
}

export function adaptAgentInfo(p: AgentFields) {
  const st = oneLine(p.status)
  const width = num(p.columns)
  return {
    id: typeof p.id === 'string' && p.id !== '' ? p.id : null,
    parentId: typeof p.parentId === 'string' && p.parentId !== '' ? p.parentId : null,
    st,
    live: st === '' || LIVE.has(st),
    tokens: tokenCount(p.tokenCount),
    windowSize: tokenCount(p.contextWindowSize),
    started: num(p.startTime),
    model: oneLine(p.model),
    effort: typeof p.effort === 'number' && Number.isFinite(p.effort)
      ? String(p.effort) : oneLine(p.effort),
    desc: oneLine(p.label) || oneLine(p.description),
    cols: width !== null && width > 0 ? width : 120,
  }
}
