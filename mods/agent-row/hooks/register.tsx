// cc-pills 的 subagent 面板，写成 mod 的 AgentRow 渲染点（subagentStatusLine 已弃用）。
//
// 一行 = 描述 + 模型 / effort / tok（与实测增速）/ ctx 剩余 / 时长 + 非运行态的状态标签。
// 数据全部来自引擎的 AgentInfo，不再解析 transcript、不再有共享状态与锁。
//
// 分层上色（12-16 用户裁定，并排多行时先看描述和异常）：描述不加色最醒目；模型 / effort / tok / 时长次一级（dim）；
// 只有分隔符用亮黑——它在 Catppuccin 等主题上对比度只有约 2.5，不能拿来写信息；增速青、ctx 标签绿、剩余 <30% 黄、<10% 红加粗；状态标签 failed / error 红，
// waiting / pending 黄，其余次一级。mod 拿不到主栏色板，用户终端深浅都有，所以只用终端自己的 16 色与属性。
// 颜色只来自下面的常量；外部文本里的 ESC 在 oneLine 已剔除。宽度、截断与逐级降级一律按去色文本算：
// 先把各段（文字, 样式）算好，最后才 paint 成转义序列，dw / cut 从不看到转义。
//
// 宽度按显示宽度算（1、2 字节 UTF-8 字符各占 1 列，3/4 字节占 2 列，已知按 1 列显示的
// 3 字节符号除外）——与 statusline-command.sh 的 dw() 同一模型。`columns` 是引擎量出的顶层行宽度，
// 嵌套行的连接符每层再占 2 列，要自己减掉。
//
// 速率不用 tokenSamples：文档只说「约五秒一次」，换算成每秒要假设间隔，违背「不显示
// 推算值」的原则。改为本模块自己记 tokenCount 上次「变化」的（时刻, 读数），两个变化点
// 之间求差。基线不能按「上次被问到的时刻」推进：引擎约 5 秒才读一次 tokenCount，而同一行
// 会因 label / rowIds / 状态变化与定时重画被多次询问，读数没变就挪基线，下一次读数到来时 5 秒的
// 增量会被算进 1–3 秒里（实测偏高 2–5 倍）。

import { adaptAgentInfo } from './agent-info.ts'
import type { Register } from 'claude-code'

type Style = '' | 'sub' | 'weak' | 'green' | 'yellow' | 'red' | 'redBold' | 'cyan'
type Span = readonly [text: string, style: Style]

// 每种样式独立开关：开的只有自己设的属性，关的只关自己开的（22 关粗体 / dim，39 关前景色），
// 不用 0 全复位，免得清掉引擎在整行上设的样式。粗体与颜色各发一条，免得解析器不认 1;31 这种合写。
const SGR: Record<Exclude<Style, ''>, readonly [open: string, close: string]> = {
  sub: ['\x1b[2m', '\x1b[22m'],
  weak: ['\x1b[90m', '\x1b[39m'],
  green: ['\x1b[32m', '\x1b[39m'],
  yellow: ['\x1b[33m', '\x1b[39m'],
  red: ['\x1b[31m', '\x1b[39m'],
  redBold: ['\x1b[1m\x1b[31m', '\x1b[22m\x1b[39m'],
  cyan: ['\x1b[36m', '\x1b[39m'],
}

const plain = (spans: readonly Span[]) => spans.map(([t]) => t).join('')

// 相邻同样式的段合并成一对转义；没有样式或文字为空的段原样输出。每个着色段自己开自己关。
function paint(spans: readonly Span[]): string {
  const merged: Span[] = []
  for (const [t, st] of spans) {
    if (!t) continue
    const last = merged[merged.length - 1]
    if (last && last[1] === st) merged[merged.length - 1] = [last[0] + t, st]
    else merged.push([t, st])
  }

  return merged.map(([t, st]) => st ? SGR[st][0] + t + SGR[st][1] : t).join('')
}

const FAILED = new Set(['failed', 'error'])
const WAITING = new Set(['waiting', 'pending'])

const NARROW = new Set([0x2026, 0x2191, 0x2193, 0x21ba, 0x21bb, 0x21e1, 0x21e3])

function cw(cp: number): number {
  if (NARROW.has(cp)) return 1
  return cp > 0x7ff ? 2 : 1
}

export function dw(s: string): number {
  let n = 0
  for (const ch of s) n += cw(ch.codePointAt(0) as number)
  return n
}

export function cut(s: string, n: number): string {
  if (dw(s) <= n) return s
  if (n < 2) return ''
  let out = ''
  let w = 0
  for (const ch of s) {
    const c = cw(ch.codePointAt(0) as number)
    if (w + c > n - 1) break
    out += ch
    w += c
  }
  return out ? out + '…' : ''
}

// 与主栏和累计统计使用相同的单位进位边界，直接按最终显示精度四舍五入。
export function kfmt(n: number): string {
  if (n >= 999_450_000) return `${Math.round(n / 1e8) / 10}B`
  if (n >= 99_950_000) return `${Math.round(n / 1e6)}M`
  if (n >= 999_500) return `${Math.round(n / 1e5) / 10}M`
  if (n >= 999.5) return `${Math.round(n / 1000)}k`
  return `${Math.round(n)}`
}

export function dfmt(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`
  if (s < 86400) return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`
  return `${Math.floor(s / 86400)}d${Math.floor((s % 86400) / 3600)}h`
}

const RATE_HOLD = 10_000   // 读数不再变化后，上一段速率最多再显示这么久（毫秒）

// 有行在显示时长时，隔这么久要求宿主重画一次：宿主只在行的属性变化时重新询问，读数停住后时长与
// 过期的速率都会停在旧画面上。与宿主读 tokenCount 的间隔一样取 5 秒：时长最多落后这么久，重画也
// 不比宿主自己的刷新更密。
const REPAINT_MS = 5000

const INDENT = 2        // 嵌套行的连接符每层占的列数
const MAX_DEPTH = 16    // 沿 parentId 数层数的上限：坏数据成环时也数得完

const STALE_MS = 3_600_000   // 条目超过这么久没更新就在扫描时删掉
const SWEEP_EVERY = 60_000   // 距上次扫描满这么久才再扫一次，免得每次渲染都遍历

// 删掉超过一小时没更新的条目，返回删了几条。时钟回拨（now < t）的条目年龄为负、不算过期，
// 留给渲染里 dt < 0 的重置分支处理。
export function sweepStale(m: Map<string, { t: number }>, now: number): number {
  let n = 0
  for (const [k, v] of m) {
    if (now - v.t > STALE_MS) { m.delete(k); n++ }
  }

  return n
}

export const register: Register = on => {
  // 每行的速率基线：tokenCount 上次变化的（时刻, 读数）与那一段算出的速率。
  // 模块变量随重载清零，最多丢一段速率。
  const seen = new Map<string, { t: number; k: number; r: number | null }>()
  // 每行由哪一行派生（主循环派生的为 null）：hook 只拿得到本行的 parentId，数层数要靠别的行记下的。
  const parents = new Map<string, { t: number; up: string | null }>()

  let lastSweep = -Infinity
  let repaintPending = false   // 已经排了一次重画、还没到点：全部行共用这一个

  // 一行上面有几层：从它的 parentId 往上数，祖先行还没画过时会少算，下一次重画补上。
  const depthOf = (up: string | null, room: number): number =>
    up === null || room === 0 ? 0 : 1 + depthOf(parents.get(up)?.up ?? null, room - 1)

  on('ui.render', { component: 'AgentRow' }, async ($, e, next) => {
    const p = e.props
    const now = await $.clock.now()
    // 宿主不再渲染某行又没有收尾渲染时，它的条目不会被上面的删除分支碰到：渲染别的行时顺手扫一次。
    // 时钟回拨（now < lastSweep）时也扫并以现在为准，免得停在未来时刻不再扫描。
    if (now - lastSweep >= SWEEP_EVERY || now < lastSweep) {
      lastSweep = now
      sweepStale(seen, now)
      sweepStale(parents, now)
    }
    const { id, parentId, st, live, tokens, windowSize, started, model, effort, desc, cols: topCols } = adaptAgentInfo(p)

    if (id !== null) parents.set(id, { t: now, up: parentId })
    const cols = Math.max(1, topCols - INDENT * depthOf(parentId, MAX_DEPTH))

    // ── 速率：两个读数变化点之间求差（间隔 ≥1 s 且 <600 s、读数增加、≥1 tok/s 才显示）──
    let rate: number | null = null
    if (id !== null) {
      if (!live || tokens === 0) {
        seen.delete(id)
      } else if (tokens !== null) {
        const prev = seen.get(id)
        const dt = prev ? now - prev.t : 0
        if (!prev || dt < 0 || tokens < prev.k) {
          // 首次读数、时钟回拨或上下文压缩，从当前读数重新起算。
          // 剪枝规则（12-10 去掉 256 条上限，12-11 用户裁定改成按时间）：只删超过一小时没更新的
          // 条目（sweepStale）。读数间隔 ≥600 s 本来就不算速率、从当前读数重新起算，RATE_HOLD 只有
          // 10 s，所以删掉一小时前的条目不会算出跨越停顿的假速率：重建后的基线是当前时刻与读数，
          // 之后的速率只覆盖重建之后的区间（只会偏低）。唯一的可见差别：被扫掉后读数未变又渲染一次，
          // 读数第一次变化那一帧会显示按重建时刻起算的速率，而不是空着。其余条目在行结束或读数为 0 时删除。
          seen.set(id, { t: now, k: tokens, r: null })
        } else if (tokens !== prev.k && dt >= 1000) {
          // 读数增加：以两个变化点的间隔计算，间隔过久时重新取样。
          const r = dt < 600_000 ? (tokens - prev.k) / (dt / 1000) : null
          seen.set(id, { t: now, k: tokens, r })
          rate = r
        } else if (prev.r !== null && dt < RATE_HOLD) {
          // 读数没变（或距上次变化不足 1 s，不推进基线）：沿用上一段的速率，过期就隐藏
          rate = prev.r
        }
      }
    }

    const shortModel = model.replace(/^claude-/, '').replace(/\[1m\]$/, '')
    // token 为 0 = 还没读到第一次用量，不显示「tok 0」或「ctx 剩100%」
    const tokCount = tokens !== null && tokens > 0 ? kfmt(tokens) : ''
    const tok: Span[] = tokCount ? [[`tok ${tokCount}`, 'sub']] : []
    let rateText = ''
    if (tokCount && rate !== null && rate >= 1) {
      // 999.5 起就走 k 格式（四舍五入到 0.1k）：否则 999.7 会被 round 成四位的 ↑1000/s
      rateText = rate >= 999.5
        ? `↑${(Math.round(rate / 100) / 10).toFixed(1)}k/s`
        : `↑${Math.round(rate)}/s`
    }
    let ctx: Span[] = []
    if (tokens !== null && tokens > 0 && windowSize !== null && windowSize > 0) {
      const left = Math.max(0, Math.min(100, Math.floor(((windowSize - tokens) * 100) / windowSize)))
      // 不只靠颜色传达：< 20% 仍带 ⚠
      ctx = [['ctx ', 'green'], [`剩${left}%${left < 20 ? '⚠' : ''}`, left < 10 ? 'redBold' : left < 30 ? 'yellow' : 'sub']]
    }
    const duration: Span[] = live && started !== null && started > 1e12 ? [[dfmt((now - started) / 1000), 'sub']] : []
    if (duration.length && !repaintPending) {
      repaintPending = true
      $.clock.after(REPAINT_MS, () => {
        repaintPending = false
        $.ui.invalidate('ui.render')
      })
    }

    // 只有 running / 空状态不加标签，pending / waiting 仍为活跃态但带状态。
    let tagText = st !== '' && st !== 'running' ? `[${st}]` : ''
    if (dw(tagText) > cols) {
      // 上游可能增加任意长度的状态名。先尽可能保留括号，不让仅有状态的行超宽。
      tagText = cols >= 4 ? `[${cut(st, cols - 2) || '…'}]` : cut(st, cols) || (cols >= 1 ? '…' : '')
    }
    // 颜色按原状态名定（截断只改显示）；未知状态名次一级
    const tag: Span[] = tagText ? [[tagText, FAILED.has(st) ? 'red' : WAITING.has(st) ? 'yellow' : 'sub']] : []
    const tagSpace = tagText ? dw(tagText) + 1 : 0
    const withRate: Span[] = rateText ? [...tok, [' ', 'sub'], [rateText, 'cyan']] : tok
    // 模型与 effort 是同一件事，之间用空格；其余段之间用「 · 」
    const parts: Span[][] = [
      shortModel ? [[shortModel, 'sub']] : [], effort ? [[effort, 'sub']] : [], withRate, ctx, duration,
    ]
    const join = (): Span[] => {
      const out: Span[] = []
      let prev = -1
      parts.forEach((p, i) => {
        if (!p.length) return
        if (prev >= 0) out.push(prev === 0 && i === 1 ? [' ', 'sub'] : [' · ', 'weak'])
        out.push(...p)
        prev = i
      })

      return out
    }
    let tail = join()
    // 即使完全不画描述，尾段本身也可能超宽。按 bash 面板同样的顺序逐级降级，
    // 尽量保留 ctx 警告和状态标签；只改变显示，不影响上面的速率采样。
    for (const [i, v] of [[2, tok], [1, []], [0, []], [4, []], [2, []], [3, []]] as const) {
      if (dw(plain(tail)) + tagSpace <= cols) break
      parts[i] = [...v]
      tail = join()
    }

    // ── 描述按剩余显示宽度截断 ──
    const sepTail: Span[] = tail.length ? [['  — ', 'weak'], ...tail] : []
    // 预算不足 4 列就不放描述（与 bash 面板同阈值）：剩 2–3 列只能挤出「r…」这样的残片
    const budget = cols - dw(plain(sepTail)) - tagSpace
    const desc2 = desc && budget >= 4 ? cut(desc, budget) : ''
    const base: Span[] = desc2 ? [[desc2, ''], ...sepTail] : tail
    const body = paint(base.length && tag.length ? [...base, [' ', ''], ...tag] : [...base, ...tag])

    // body 为空串等于「隐藏该行」：什么都没有可显示时原样放行，让引擎画自己的行
    if (!body) return next(e)

    // label 交给正文：否则引擎会在行首再画一遍同名摘要。手机端例外：它保留自己的行、把 body 画在
    // 下面，改过的 label 会显示在那一行里，清空就没了名字（按类型声明，未在真机上看过）。
    return next({ ...e, props: e.surface === 'mobile' ? { ...p, body } : { ...p, body, label: '' } })
  })
}
