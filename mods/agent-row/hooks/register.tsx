// cc-pills 的 subagent 面板，写成 mod 的 AgentRow 渲染点（subagentStatusLine 已弃用）。
//
// 一行 = 描述 + 模型 / effort / tok（与实测增速）/ ctx 剩余 / 时长 + 非运行态的状态标签。
// 数据全部来自引擎的 AgentInfo，不再解析 transcript、不再有共享状态与锁。
//
// 宽度按显示宽度算（1、2 字节 UTF-8 字符各占 1 列，3/4 字节占 2 列，已知按 1 列显示的
// 3 字节符号除外）——与 statusline-command.sh 的 dw() 同一模型。`columns` 由面板实测。
//
// 速率不用 tokenSamples：文档只说「约五秒一次」，换算成每秒要假设间隔，违背「不显示
// 推算值」的原则。改为本模块自己记 tokenCount 上次「变化」的（时刻, 读数），两个变化点
// 之间求差。基线不能按「上次被问到的时刻」推进：引擎约 5 秒才读一次 tokenCount，而同一行
// 会因 label / rowIds / 状态变化被多次询问，读数没变就挪基线，下一次读数到来时 5 秒的
// 增量会被算进 1–3 秒里（实测偏高 2–5 倍）。

import { adaptAgentInfo } from './agent-info.ts'
import type { Register } from 'claude-code'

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

  let lastSweep = -Infinity

  on('ui.render', { component: 'AgentRow' }, async ($, e, next) => {
    const p = e.props
    const now = await $.clock.now()
    // 宿主不再渲染某行又没有收尾渲染时，它的条目不会被上面的删除分支碰到：渲染别的行时顺手扫一次。
    // 时钟回拨（now < lastSweep）时也扫并以现在为准，免得停在未来时刻不再扫描。
    if (now - lastSweep >= SWEEP_EVERY || now < lastSweep) {
      lastSweep = now
      sweepStale(seen, now)
    }
    const { id, st, live, tokens, windowSize, started, model, effort, desc, cols } = adaptAgentInfo(p)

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
    const tok = tokens !== null && tokens > 0 ? `tok ${kfmt(tokens)}` : ''
    let rateText = ''
    if (tok && rate !== null && rate >= 1) {
      // 999.5 起就走 k 格式（四舍五入到 0.1k）：否则 999.7 会被 round 成四位的 ↑1000/s
      rateText = rate >= 999.5
        ? ` ↑${(Math.round(rate / 100) / 10).toFixed(1)}k/s`
        : ` ↑${Math.round(rate)}/s`
    }
    let ctx = ''
    if (tokens !== null && tokens > 0 && windowSize !== null && windowSize > 0) {
      const left = Math.max(0, Math.min(100, Math.floor(((windowSize - tokens) * 100) / windowSize)))
      ctx = `ctx 剩${left}%${left < 20 ? '⚠' : ''}`
    }
    const duration = live && started !== null && started > 1e12 ? dfmt((now - started) / 1000) : ''

    // 只有 running / 空状态不加标签，pending / waiting 仍为活跃态但带状态。
    let tag = st !== '' && st !== 'running' ? `[${st}]` : ''
    if (dw(tag) > cols) {
      // 上游可能增加任意长度的状态名。先尽可能保留括号，不让仅有状态的行超宽。
      tag = cols >= 4 ? `[${cut(st, cols - 2) || '…'}]` : cut(st, cols) || (cols >= 1 ? '…' : '')
    }
    const tagSpace = tag ? dw(tag) + 1 : 0
    const parts = [shortModel, effort, tok + rateText, ctx, duration]
    const join = () => parts.filter(Boolean).join(' · ')
    let tail = join()
    // 即使完全不画描述，尾段本身也可能超宽。按 bash 面板同样的顺序逐级降级，
    // 尽量保留 ctx 警告和状态标签；只改变显示，不影响上面的速率采样。
    for (const [i, v] of [[2, tok], [1, ''], [0, ''], [4, ''], [2, ''], [3, '']] as const) {
      if (dw(tail) + tagSpace <= cols) break
      parts[i] = v
      tail = join()
    }

    // ── 描述按剩余显示宽度截断 ──
    const sepTail = tail ? `  — ${tail}` : ''
    // 预算不足 4 列就不放描述（与 bash 面板同阈值）：剩 2–3 列只能挤出「r…」这样的残片
    const budget = cols - dw(sepTail) - tagSpace
    const desc2 = desc && budget >= 4 ? cut(desc, budget) : ''
    const base = desc2 ? desc2 + sepTail : tail
    const body = [base, tag].filter(Boolean).join(' ')

    // body 为空串等于「隐藏该行」：什么都没有可显示时原样放行，让引擎画自己的行
    if (!body) return next(e)

    // label 交给正文：否则引擎会在行首再画一遍同名摘要
    return next({ ...e, props: { ...p, body, label: '' } })
  })
}
