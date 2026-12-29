import { adaptAgentInfo } from './agent-info.ts'
import display from './display-cases.ts'
import { expect, mock, test } from 'claude-code/testing'
import { dw, kfmt, register, sweepStale } from './register.tsx'

// AgentRow 的输入是 AgentInfo 再加 rowIds / columns / body / isHidden。
function row(over: Record<string, unknown> = {}) {
  return {
    plugin: 'cc-pills-agent-row',
    component: 'AgentRow',
    requestId: 'a1',
    props: {
      id: 'a1',
      description: '审查这个模块的并发写与残锁恢复逻辑',
      type: 'Explore',
      status: 'running',
      taskStatus: 'running',
      tokenCount: 250_000,
      contextWindowSize: 1_000_000,
      model: 'claude-opus-5-5[1m]',
      effort: 'high',
      startTime: Date.now() - 125_000,
      rowIds: ['a1'],
      columns: 120,
      isHidden: false,
      ...over,
    },
  } as const
}

// body 里的 SGR 是引擎自己解析的；测试里代替引擎的钩子把 body 画成一格 Text，而 Text 的文字子节点
// 引擎不收转义（「a text child holds a control character」），所以钩子先去掉 SGR 再画。
// 断言因此按去色文本比对；颜色另外按原始 body（raw）断言。
// eslint-disable-next-line no-control-regex
const SGR = /\x1b\[[0-9;]*m/g
const strip = (s: string) => s.replace(SGR, '')

// 引擎那一层在测试里由下面这个钩子代替：它把 mod 写进行内容的 body 去色后画成一格文字。
// 返回的是去色后的 body 字符串，断言按显示宽度看的就是它；渲染函数的 raw 是最近一次的原始 body。
function harness($: any, on: any) {
  // on() 只能在第一次用到 $ 之前注册：一次注册，多次挂载
  let raw = ''
  on('clock.now', () => ({ value: Date.now() }))
  on('ui.render', ($: any, e: any) => {
    const { Text } = $.ui.resolve(e)
    raw = String(e.props.body ?? '')

    return Text({ children: strip(raw) })
  })

  const render = async (over: Record<string, unknown> = {}) => {
    const ui = await $.ui.mount({ ...row(over), surface: 'terminal' })
    const text = (await ui.find({ type: 'Text' }))?.text ?? ''
    await ui.unmount()

    return text
  }

  return Object.assign(render, { raw: () => raw })
}

test('a running row carries model, tokens, context left and duration', async ($, on) => {
  const text = await harness($, on)()

  expect(text).toContain('opus-5-5 high · tok 250k')
  expect(text).toContain('ctx 剩75%')
  expect(text).toMatch(/2m0\ds/)
  expect(text).not.toContain('[running]')
})

test('exactly twenty percent remaining stays outside the warning band', async ($, on) => {
  const text = await harness($, on)({ tokenCount: 800_000, contextWindowSize: 1_000_000 })
  expect(text).toContain('ctx 剩20%')
  expect(text).not.toContain('⚠')
})

test('a finished row shows its status and no duration', async ($, on) => {
  const text = await harness($, on)({ status: 'completed' })

  expect(text).toContain('[completed]')
  expect(text).not.toMatch(/\dm\d\ds/)
})

test('a Chinese description is cut to the measured columns', async ($, on) => {
  const body = harness($, on)
  const wide = await body()
  expect(wide).toContain('审查这个模块的并发写')

  // 70 列放不下整段描述，必须截断且带省略号
  const narrow = await body({ columns: 70 })
  expect(narrow).toContain('…')
  expect(narrow).not.toContain('审查这个模块的并发写与残锁恢复逻辑')

  // 40 列连描述都放不下：只剩行尾，且不以孤零零的分隔符开头
  const cramped = await body({ columns: 40 })
  expect(cramped.startsWith('opus-5-5')).toBe(true)
})

test('a task with no readings yet hides tok and context', async ($, on) => {
  const text = await harness($, on)({ tokenCount: 0, contextWindowSize: undefined })

  expect(text).not.toContain('tok 0')
  expect(text).not.toContain('ctx')
})

test('a missing columns falls back to 120', async ($, on) => {
  const text = await harness($, on)({ columns: undefined })

  expect(text).toContain('审查这个模块的并发写')
})

test('a pending row is tagged, a running one is not', async ($, on) => {
  const body = harness($, on)
  expect(await body({ status: 'pending' })).toContain('[pending]')
  expect(await body({ status: 'running' })).not.toContain('[running]')
})

test('a status tag without other content has no leading space', async ($, on) => {
  const body = harness($, on)
  expect(await body({ label: '', description: '', model: undefined, effort: undefined,
    tokenCount: 0, contextWindowSize: undefined, startTime: undefined,
    status: 'failed' })).toBe('[failed]')
})

test('a bare agent leaves the row to the engine instead of hiding it', async ($, on) => {
  // body === "" 按「隐藏该行」处理：什么字段都没有时必须原样放行，否则这一行整个消失
  let seen: unknown = 'unset'
  on('clock.now', () => ({ value: Date.now() }))
  on('ui.render', ($: any, e: any) => {
    seen = e.props.body
    const { Text } = $.ui.resolve(e)

    return Text({ children: 'engine' })
  })
  const ui = await $.ui.mount({
    ...row({ description: '', label: '', model: undefined, tokenCount: 0,
      contextWindowSize: undefined, effort: undefined, startTime: undefined }),
    surface: 'terminal',
  })
  await ui.unmount()

  expect(seen).toBeUndefined()
})

test('measured token rate appears after >=1s and warns when context < 20%', async ($, on) => {
  let now = 1_700_000_000_000
  on('clock.now', () => ({ value: now }))
  on('ui.render', ($: any, e: any) => {
    const { Text } = $.ui.resolve(e)

    return Text({ children: strip(String(e.props.body ?? '')) })
  })
  const render = async (over: Record<string, unknown>) => {
    const ui = await $.ui.mount({ ...row(over), surface: 'terminal' })
    const text = (await ui.find({ type: 'Text' }))?.text ?? ''
    await ui.unmount()

    return text
  }

  // 首帧记基线，无速率
  const first = await render({ id: 'rate1', tokenCount: 100_000, contextWindowSize: 1_000_000 })
  expect(first).not.toContain('↑')

  // 2 秒后增加 5000 tok → ↑2.5k/s，且剩余 < 20% 带 ⚠
  now += 2000
  const second = await render({ id: 'rate1', tokenCount: 105_000, contextWindowSize: 120_000 })
  expect(second).toContain('↑2.5k/s')
  expect(second).toContain('ctx 剩12%⚠')
})

test('kfmt never emits a four-digit mantissa and negative inputs are ignored', async ($, on) => {
  for (const n of [999_499, 999_500, 99_950_000, 999_450_000, 999_499_999, 999_500_000]) {
    expect(kfmt(n)).not.toMatch(/^1000/)
  }
  expect(kfmt(999_499_999)).toBe('1B')
  expect(kfmt(101_460_000)).toBe('101M')
  expect(kfmt(1_250_000_000)).toBe('1.3B')

  const text = await harness($, on)({ tokenCount: -50, columns: -10 })
  expect(text).not.toContain('tok')
  expect(text).not.toContain('ctx')
  expect(text).toContain('审查这个模块的并发写')
})

test('oversized counts are hidden and Unicode separators stay on one line', async ($, on) => {
  const render = harness($, on)
  for (const [description, expected] of display.singleLine) {
    const text = await render({ tokenCount: 999_950_000_000, description })
    expect(text).toContain(expected)
    expect(text).not.toContain('tok')
    expect(text).not.toContain('ctx')
  }
  expect(await render({ tokenCount: 999_949_999_999 })).toContain('tok 999.9B')
})

test('zero tokenCount hides context even with windowSize, strips controls and handles bad effort', async ($, on) => {
  const render = harness($, on)
  const text = await render({
    tokenCount: 0,
    contextWindowSize: 1_000_000,
    description: 'clean\x1b[31m\u009btext\nline2',
    effort: { bad: 1 },
  })
  expect(text).not.toContain('tok')
  expect(text).not.toContain('ctx')
  expect(render.raw().startsWith('clean[31mtext line2')).toBe(true)   // 描述里的 ESC 已剔除，描述段本身不着色
  expect(text).not.toContain('[object Object]')
  expect(text).toContain('clean[31mtext line2')
})

test('clock rollback resets rate baseline and narrow CJK cut emits no bare ellipsis', async ($, on) => {
  let now = 1_700_000_010_000
  on('clock.now', () => ({ value: now }))
  on('ui.render', ($: any, e: any) => {
    const { Text } = $.ui.resolve(e)

    return Text({ children: strip(String(e.props.body ?? '')) })
  })
  const render = async (over: Record<string, unknown>) => {
    const ui = await $.ui.mount({ ...row(over), surface: 'terminal' })
    const text = (await ui.find({ type: 'Text' }))?.text ?? ''
    await ui.unmount()

    return text
  }

  await render({ id: 'rb1', tokenCount: 100_000 })
  // 时钟回拨后基线重置，之后推进 2s 能正常算出速率（不冻结）
  now -= 5000
  expect(await render({ id: 'rb1', tokenCount: 100_000 })).not.toContain('↑')
  now += 2000
  expect(await render({ id: 'rb1', tokenCount: 104_000 })).toContain('↑2.0k/s')

  now += 600_000
  expect(await render({ id: 'rb1', tokenCount: 800_000 })).not.toContain('↑')

  // 预算恰剩 2 列遇宽字符时，不得拼出孤零零的「…  — 」
  const tight = await render({
    id: 'rb2',
    description: '中文描述',
    model: 'opus-5',
    effort: undefined,
    tokenCount: 0,
    contextWindowSize: undefined,
    startTime: undefined,
    columns: 12,
  })
  expect(tight.startsWith('…')).toBe(false)
})

test('waiting status is treated as live and durations >=24h format as XdYh', async ($, on) => {
  let now = 1_700_000_100_000
  on('clock.now', () => ({ value: now }))
  on('ui.render', ($: any, e: any) => {
    const { Text } = $.ui.resolve(e)

    return Text({ children: strip(String(e.props.body ?? '')) })
  })
  const render = async (over: Record<string, unknown>) => {
    const ui = await $.ui.mount({ ...row(over), surface: 'terminal' })
    const text = (await ui.find({ type: 'Text' }))?.text ?? ''
    await ui.unmount()

    return text
  }

  await render({ id: 'wt1', status: 'waiting', tokenCount: 100_000 })
  now += 2000
  const text = await render({
    id: 'wt1',
    status: 'waiting',
    tokenCount: 104_000,
    startTime: now - 90_000_000,
  })
  expect(text).toContain('↑2.0k/s')
  expect(text).toContain('1d1h')
  expect(text).toContain('[waiting]')
})

// 假时钟 + 把 body 画成一格文字的假引擎；返回 [推进时钟, 渲染]
function clocked($: any, on: any, start: number) {
  let now = start
  on('clock.now', () => ({ value: now }))
  on('ui.render', ($: any, e: any) => {
    const { Text } = $.ui.resolve(e)

    return Text({ children: strip(String(e.props.body ?? '')) })
  })
  const render = async (over: Record<string, unknown>) => {
    const ui = await $.ui.mount({ ...row(over), surface: 'terminal' })
    const text = (await ui.find({ type: 'Text' }))?.text ?? ''
    await ui.unmount()

    return text
  }

  return [(ms: number) => { now += ms }, render] as const
}

// 不经引擎直接驱动 register：on 只收下处理函数，$ 只有假时钟与重画请求，next 原样返回。挂载一次要几毫秒到
// 几百毫秒（看机器负载），要问几十上百次的用例走这里，免得撞上 5 秒的单例超时；body 能否被引擎
// 接受由上面走引擎的用例守着。返回 [推进时钟, 渲染, 原始渲染, 定时记录]，渲染结果是 body（原样放行
// 时为 null）；推进时钟会触发到点的 $.clock.after 回调。
function direct(start: number) {
  let now = start
  let handler: any
  register(((_name: string, _filter: unknown, h: unknown) => { handler = h }) as any)
  const timers = { waits: [] as number[], pending: [] as { due: number; fn: () => void }[], invalidated: [] as string[] }
  const $ = {
    clock: {
      now: async () => now,
      after: (ms: number, fn: () => void) => { timers.waits.push(ms); timers.pending.push({ due: now + ms, fn }) },
    },
    ui: { invalidate: (event: string) => { timers.invalidated.push(event) } },
  }
  const renderRaw = async (over: Record<string, unknown> = {}) => {
    const e = { props: { ...row(over).props } }
    const out = await handler($, e, (x: unknown) => x)

    return out === e ? null : (out.props.body as string)
  }
  // 绝大多数用例只看文字：去色后比对。颜色用 renderRaw 断言
  const render = async (over: Record<string, unknown> = {}) => {
    const raw = await renderRaw(over)

    return raw === null ? null : strip(raw)
  }

  const tick = (ms: number) => {
    now += ms
    const due = timers.pending.filter(t => t.due <= now)
    timers.pending = timers.pending.filter(t => t.due > now)
    for (const t of due) t.fn()
  }

  return [tick, render, renderRaw, timers] as const
}

test('a narrow row preserves context warnings and status without overflowing', async () => {
  const start = 1_700_000_100_000
  const [tick, render] = direct(start)
  const base = {
    id: 'narrow', status: 'waiting', effort: 'xhigh', tokenCount: 900_000,
    startTime: start - 895_000, description: '审查并发写'.repeat(7),
  }
  await render(base)
  tick(5000)
  for (const columns of [24, 30, 35, 40, 50, 60, 65, 70, 80]) {
    const text = await render({ ...base, columns, tokenCount: 905_000 }) ?? ''
    expect(dw(text)).toBeLessThanOrEqual(columns)
    expect(text).toContain('ctx 剩9%⚠')
    expect(text.endsWith('[waiting]')).toBe(true)
    expect(text).not.toMatch(/^[ ·—]/)
    if (columns === 80) {
      for (const part of ['opus-5-5', 'xhigh', 'tok 905k ↑1.0k/s', '15m00s']) {
        expect(text).toContain(part)
      }
    }
  }
})

test('an unusually long standalone status is shortened without losing its brackets', async () => {
  const [, render] = direct(1_700_000_100_000)
  expect(await render({
    status: '上游自定义状态'.repeat(3), columns: 8, description: '',
    model: '', effort: undefined, tokenCount: 0,
  })).toBe('[上游…]')
})

test('a row asked more often than its tokens are read never inflates the rate', async ($, on) => {
  // 引擎约 5 秒读一次 tokenCount，同一行却会因 label / rowIds 变化被多次询问。真实速率
  // 1000 tok/s、每秒问一次：基线若按「被问到的时刻」推进，5 秒的增量会算进 1 秒里（↑5.0k/s）。
  const [tick, render] = clocked($, on, 1_700_000_200_000)
  const shown: string[] = []
  for (let s = 0; s <= 16; s++) {
    const text = await render({ id: 'poll', tokenCount: 100_000 + Math.floor(s / 5) * 5000 })
    const m = text.match(/↑\S+/)
    if (m) shown.push(m[0])
    tick(1000)
  }
  expect(shown.length).toBeGreaterThan(8)          // 两次读数之间沿用上一段速率，不闪烁
  expect(new Set(shown)).toEqual(new Set(['↑1.0k/s']))
})

test('a rate is dropped once the reading stops changing, and compaction resets it', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_000_300_000)
  await render({ id: 'hold', tokenCount: 100_000 })
  tick(5000)
  expect(await render({ id: 'hold', tokenCount: 110_000 })).toContain('↑2.0k/s')
  tick(9000)
  expect(await render({ id: 'hold', tokenCount: 110_000 })).toContain('↑2.0k/s')
  tick(1000)                                        // 10 秒没有新读数：不再冒充当前速率
  expect(await render({ id: 'hold', tokenCount: 110_000 })).not.toContain('↑')
  tick(5000)                                        // 读数回落（压缩后）：不出负速率，从这里重新起算
  expect(await render({ id: 'hold', tokenCount: 40_000 })).not.toContain('↑')
  tick(5000)
  expect(await render({ id: 'hold', tokenCount: 45_000 })).toContain('↑1.0k/s')
  tick(250)
  expect(await render({ id: 'hold', tokenCount: 20_000 })).not.toContain('↑')
  tick(2000)
  expect(await render({ id: 'hold', tokenCount: 21_000 })).toContain('↑500/s')
})

test('a zero placeholder is not a measured token count', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_000_300_000)
  await render({ id: 'first', tokenCount: 0 })
  tick(5000)
  expect(await render({ id: 'first', tokenCount: 100_000 })).not.toContain('↑')
  tick(2000)
  expect(await render({ id: 'first', tokenCount: 101_000 })).toContain('↑500/s')
})

test('a rate just below 1000 renders as 1.0k/s instead of 1000/s', async ($, on) => {
  // kfmt 已防四位尾数，速率没防：999.7 tok/s 会被 round 成四位的 ↑1000/s
  const [tick, render] = clocked($, on, 1_700_000_400_000)
  await render({ id: 'r999', tokenCount: 100_000 })
  tick(1000)
  const text = await render({ id: 'r999', tokenCount: 100_999.7 })
  expect(text).toContain('↑1.0k/s')
  expect(text).not.toContain('↑1000/s')
})

test('a budget of two or three columns drops the description instead of a stub', async ($, on) => {
  const body = harness($, on)
  const bare = { tokenCount: 0, contextWindowSize: undefined, effort: undefined, startTime: undefined }
  // 尾巴 "  — opus-5" 占 11 列（— 按 2 列算）：14 列时预算 3，不放描述；15 列时预算 4，放「rev…」
  expect(await body({ ...bare, model: 'opus-5', description: 'review the write path', columns: 14 }))
    .toBe('opus-5')
  expect(await body({ ...bare, model: 'opus-5', description: 'review the write path', columns: 15 }))
    .toBe('rev…  — opus-5')
  // 状态标签也占预算：同样 15 列，带 [failed] 就放不下描述
  expect(await body({ ...bare, model: 'opus-5', description: 'review the write path', columns: 15,
    status: 'failed' })).toBe('opus-5 [failed]')
})

test('characters the engine refuses in a body are stripped before next()', async ($, on) => {
  // 引擎对 AgentRow 的 body 拒收图像占位符（U+10EEEE）、孤立代理项、行首与 U+2800 后紧跟的
  // kitty 变音符：next(改写) 一报错，整行自定义渲染就丢了。oneLine 必须在交给引擎之前剔掉。
  const body = harness($, on)
  const bare = {
    label: '', tokenCount: 0, contextWindowSize: undefined,
    effort: undefined, startTime: undefined, model: 'opus-5',
  }

  expect(await body({ ...bare, description: '\u{10eeee}abc' })).toBe('abc  — opus-5')
  expect(await body({ ...bare, description: '̅abc' })).toBe('abc  — opus-5')
  // 孤立代理项（'ab\ud800c'）在引擎层测不了（测试引擎持有的 description 与传进来的不是同一份），
  // 但 adaptAgentInfo 已导出，可直接断言剔除结果
  // 紧跟 U+2800 的 kitty 变音符仍会被拒，但 oneLine 把 U+2800 换成普通空格后就不再触发：
  // 后面的文字（含组合变音符）原样保留
  expect(await body({ ...bare, description: 'x⠀y̅z' })).toBe('x y̅z  — opus-5')
  expect(await body({ ...bare, description: '⠀̅x' })).toBe('x  — opus-5')
  // U+2800 之后的普通组合变音符、天城文元音、泰文元音、VS16 引擎都能收，不能连带剔掉
  expect(await body({ ...bare, description: '⠀ हिन्दी' })).toBe('हिन्दी  — opus-5')
  expect(await body({ ...bare, description: 'x⠀ café' })).toBe('x  café  — opus-5')
  expect(await body({ ...bare, description: '⠀ ❤️' })).toBe('❤️  — opus-5')
})

test('isolated surrogates are removed by adaptAgentInfo', () => {
  expect(adaptAgentInfo({ description: 'ab\ud800c' }).desc).toBe('abc')
  expect(adaptAgentInfo({ description: '👍🏽 ok' }).desc).toBe('👍🏽 ok')
})

test('ordinary emoji and combining accents survive oneLine', async ($, on) => {
  // 剔代理项不能误伤成对的代理项（正常 emoji），行首门槛也不能碰词中的重音
  const body = harness($, on)
  const bare = {
    label: '', tokenCount: 0, contextWindowSize: undefined,
    effort: undefined, startTime: undefined, model: 'opus-5',
  }

  expect(await body({ ...bare, description: '\u{1f44d}\u{1f3fd} ok' })).toBe('👍🏽 ok  — opus-5')
  expect(await body({ ...bare, description: 'café' })).toBe('café  — opus-5')
})

test('whitespace is folded the way the bash panel folds it', async ($, on) => {
  const text = await harness($, on)({ description: '  a   b\t\tc d\n ', label: '' })
  expect(text.startsWith('a   b c d  — ')).toBe(true)
})

test('the label wins over the description and is cleared everywhere but on mobile', async ($, on) => {
  // label 是模型写的进度摘要，优先于 description；正文已经带上它，props.label 必须清空，
  // 否则引擎会在行首再画一遍。手机端保留自己的行、body 画在下面，清空会让那一行没了名字
  let label: unknown = 'unset'
  on('clock.now', () => ({ value: Date.now() }))
  on('ui.render', ($: any, e: any) => {
    label = e.props.label
    const { Text } = $.ui.resolve(e)

    return Text({ children: strip(String(e.props.body ?? '')) })
  })
  for (const surface of ['terminal', 'desktop', 'vscode', 'mobile'] as const) {
    const ui = await $.ui.mount({
      ...row({ label: '第 3 步：跑测试', description: '审查并发写' }),
      surface,
    })
    const text = (await ui.find({ type: 'Text' }))?.text ?? ''
    await ui.unmount()

    expect(text.startsWith('第 3 步：跑测试  — ')).toBe(true)
    expect(text).not.toContain('审查并发写')
    expect(label).toBe(surface === 'mobile' ? '第 3 步：跑测试' : '')
  }
})

test('an increase within a second neither shows a rate nor moves the baseline', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_000_500_000)
  await render({ id: 'sub', tokenCount: 100_000 })
  tick(500)
  expect(await render({ id: 'sub', tokenCount: 101_000 })).not.toContain('↑')
  tick(500)                                         // 距基线恰好 1 s：仍从原来的变化点起算
  expect(await render({ id: 'sub', tokenCount: 102_000 })).toContain('↑2.0k/s')
})

test('a finished row shows no rate and forgets its baseline', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_000_600_000)
  await render({ id: 'fin', tokenCount: 100_000 })
  tick(2000)
  expect(await render({ id: 'fin', status: 'completed', tokenCount: 104_000 })).not.toContain('↑')
  tick(2000)                                        // 条目已随结束态删除：变回运行态时从头起算
  expect(await render({ id: 'fin', tokenCount: 108_000 })).not.toContain('↑')
  tick(2000)
  expect(await render({ id: 'fin', tokenCount: 110_000 })).toContain('↑1.0k/s')
})

test('a held rate does not survive a compaction', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_000_700_000)
  await render({ id: 'cmp', tokenCount: 100_000 })
  tick(2000)
  expect(await render({ id: 'cmp', tokenCount: 104_000 })).toContain('↑2.0k/s')
  tick(2000)
  expect(await render({ id: 'cmp', tokenCount: 40_000 })).not.toContain('↑')
  tick(1000)                                        // 读数没变：回落时旧速率已清掉，不能在保留期里又冒出来
  expect(await render({ id: 'cmp', tokenCount: 40_000 })).not.toContain('↑')
})

test('a pending row is live: it keeps its rate and its duration', async ($, on) => {
  const start = 1_700_000_800_000
  const [tick, render] = clocked($, on, start)
  await render({ id: 'pd', status: 'pending', tokenCount: 100_000 })
  tick(2000)
  expect(await render({
    id: 'pd', status: 'pending', description: 'work', tokenCount: 104_000,
    startTime: start + 2000 - 125_000,
  })).toBe('work  — opus-5-5 high · tok 104k ↑2.0k/s · ctx 剩89% · 2m05s [pending]')
})

test('a rate under one token per second is not shown', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_000_900_000)
  await render({ id: 'slow', tokenCount: 1000 })
  tick(10_000)
  expect(await render({ id: 'slow', tokenCount: 1004 })).not.toContain('↑')     // 0.4 tok/s
  tick(10_000)
  expect(await render({ id: 'slow', tokenCount: 1014 })).toContain('tok 1k ↑1/s')   // 恰好 1 tok/s
})

test('a duration needs an epoch-millisecond start time and is clamped at zero', async () => {
  const start = 1_700_001_000_000
  const [, render] = direct(start)
  const bare = {
    description: 'work', model: 'm', effort: undefined, tokenCount: 0, contextWindowSize: undefined,
  }
  const at = (startTime: number) => render({ ...bare, startTime })

  expect(await at(1_700_001_000)).toBe('work  — m')          // epoch 秒：不是可信的毫秒时刻
  expect(await at(1e12)).toBe('work  — m')
  expect(await at(start + 30_000)).toBe('work  — m · 0s')    // 起点在未来：不出负数
  expect(await at(start - 59_999)).toBe('work  — m · 59s')
  expect(await at(start - 60_000)).toBe('work  — m · 1m00s')
  expect(await at(start - 3_599_000)).toBe('work  — m · 59m59s')
  expect(await at(start - 3_600_000)).toBe('work  — m · 1h00m')
  expect(await at(start - 86_399_000)).toBe('work  — m · 23h59m')
  expect(await at(start - 86_400_000)).toBe('work  — m · 1d0h')
})

test('every narrow symbol counts as one column', async () => {
  // …↑↓↺↻⇡⇣ 是 3 字节但终端按 1 列画：按 2 列算会把刚好放得下的描述多裁一段
  const [, body] = direct(1_700_001_050_000)
  const bare = {
    label: '', tokenCount: 0, contextWindowSize: undefined,
    effort: undefined, startTime: undefined, model: 'opus-5',
  }
  for (const ch of '…↑↓↺↻⇡⇣') {
    expect(await body({ ...bare, description: `a${ch}bcdef`, columns: 18 })).toBe(`a${ch}bcdef  — opus-5`)
  }
  // 换成宽字符就超出 1 列，必须截断
  expect(await body({ ...bare, description: 'a中bcdef', columns: 18 })).toBe('a中bcd…  — opus-5')
})

test('kfmt carries to the next unit exactly at the display boundary', () => {
  for (const [n, want] of display.tokens) expect(kfmt(Number(n))).toBe(want)
})

test('context left is clamped at zero when the reading exceeds the window', async ($, on) => {
  const text = await harness($, on)({ tokenCount: 1_250_000, contextWindowSize: 1_000_000 })
  expect(text).toContain('ctx 剩0%⚠')
})

test('wrong-typed fields are treated as absent, one field at a time', async () => {
  // bash 面板在坏类型输入下以这里为准（12-10 用户裁定）：只隐藏那一段，其余照常
  const start = 1_700_001_100_000
  const [, render] = direct(start)
  const base = {
    description: 'work', model: 'm', effort: 'high', tokenCount: 250_000,
    contextWindowSize: 1_000_000, startTime: start - 125_000,
  }
  const full = 'work  — m high · tok 250k · ctx 剩75% · 2m05s'
  expect(await render(base)).toBe(full)
  for (const status of [5, true, {}, ['running']]) expect(await render({ ...base, status })).toBe(full)
  for (const effort of [true, {}, { level: 'high' }, ['high']]) {
    expect(await render({ ...base, effort })).toBe('work  — m · tok 250k · ctx 剩75% · 2m05s')
  }
  for (const tokenCount of ['5', true, {}, [1]]) {
    expect(await render({ ...base, tokenCount })).toBe('work  — m high · 2m05s')
  }
  for (const contextWindowSize of ['5', true, {}, [1]]) {
    expect(await render({ ...base, contextWindowSize })).toBe('work  — m high · tok 250k · 2m05s')
  }
  for (const model of [5, true, {}, ['m']]) {
    expect(await render({ ...base, model })).toBe('work  — high · tok 250k · ctx 剩75% · 2m05s')
  }
  for (const description of [5, true, {}, ['work']]) {
    expect(await render({ ...base, description })).toBe('m high · tok 250k · ctx 剩75% · 2m05s')
  }
  // label 经引擎测不了（它不接受把非字符串的 label 改写成 ''，真实引擎只给字符串或不给），这里直接驱动
  for (const label of [5, true, {}, ['x']]) expect(await render({ ...base, label })).toBe(full)
  for (const startTime of ['5', true, {}, [1]]) {
    expect(await render({ ...base, startTime })).toBe('work  — m high · tok 250k · ctx 剩75%')
  }
})

test('a row that outlives 600 s among hundreds of others gets no rate across the gap', async () => {
  // 此前 seen 超过 256 条就按「600 s 没更新」剪枝，仍在跑、只是读数停住的行也被剪掉：随后被当成
  // 新行按当前时刻重建基线，读数一动就算出跨越整个停顿的假速率（实测 ↑99.7k/s）。条目只在行以
  // 结束态渲染或读数为 0 时删除（12-10）。
  const [tick, render] = direct(1_700_001_200_000)
  const x = {
    id: 'x', description: '', model: 'm', effort: undefined,
    contextWindowSize: undefined, startTime: undefined,
  }
  for (let i = 0; i < 300; i++) await render({ id: `busy${i}`, tokenCount: 5000 })
  await render({ ...x, tokenCount: 1000 })
  tick(601_000)
  await render({ id: 'late', tokenCount: 5000 })     // 新 id：此前在这里触发剪枝
  tick(1000)
  await render({ ...x, tokenCount: 1000 })
  tick(3000)
  expect(await render({ ...x, tokenCount: 300_000 })).toBe('m · tok 300k')
})

test('a row stalled over an hour restarts its rate from the first moving reading', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_001_000_000)
  await render({ id: 'stall', tokenCount: 100_000 })
  await render({ id: 'other', tokenCount: 1000 })
  tick(3_700_000)                                    // 停一小时多后读数才动
  expect(await render({ id: 'other', tokenCount: 1000 })).not.toContain('↑')   // 触发过期扫描
  expect(await render({ id: 'stall', tokenCount: 200_000 })).not.toContain('↑') // 第一帧没有速率
  tick(5000)
  expect(await render({ id: 'stall', tokenCount: 210_000 })).toContain('↑2.0k/s')
})

test('a stall under an hour but over 600 s behaves as before expiry existed', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_002_000_000)
  await render({ id: 'mid', tokenCount: 100_000 })
  tick(1_800_000)
  await render({ id: 'noise', tokenCount: 1000 })    // 扫描不会碰 30 分钟的条目
  expect(await render({ id: 'mid', tokenCount: 200_000 })).not.toContain('↑')   // 间隔 ≥600 s：不算速率
  tick(5000)
  expect(await render({ id: 'mid', tokenCount: 210_000 })).toContain('↑2.0k/s')
})

test('the expiry sweep leaves a healthy row rate alone', async () => {
  const [tick, render] = direct(1_700_003_000_000)
  await render({ id: 'live', tokenCount: 100_000 })
  await render({ id: 'old', tokenCount: 5000 })
  const gaps: number[] = []
  for (let i = 1; i <= 960; i++) {                   // 80 分钟里每 5 秒一帧，过了一小时 old 被扫掉
    tick(5000)
    const text = await render({ id: 'live', tokenCount: 100_000 + i * 5000 })
    if (!text?.includes('↑1.0k/s')) gaps.push(i)     // 逐帧看：清掉的基线下一帧就补回来了
  }
  expect(gaps).toEqual([])
})

test('after a sweep an unchanged reading rebuilds the baseline and the next change shows a low rate', async ($, on) => {
  const [tick, render] = clocked($, on, 1_700_004_000_000)
  await render({ id: 'rb', tokenCount: 100_000 })
  await render({ id: 'x', tokenCount: 1000 })
  tick(3_700_000)
  await render({ id: 'x', tokenCount: 1000 })        // 扫掉 rb
  expect(await render({ id: 'rb', tokenCount: 100_000 })).not.toContain('↑')   // 从当前读数重建
  tick(10_000)
  expect(await render({ id: 'rb', tokenCount: 120_000 })).toContain('↑2.0k/s') // Δ / 距重建的秒数
})

test('sweepStale drops entries over an hour old, keeps the rest and clock-rollback ones', () => {
  const m = new Map([['a', { t: 0 }], ['b', { t: 1_000 }], ['c', { t: 5_000_000 }]])
  expect(sweepStale(m, 3_600_000)).toBe(0)           // 恰好一小时不算过期（> 而非 ≥）
  expect(sweepStale(m, 3_600_001)).toBe(1)
  expect([...m.keys()]).toEqual(['b', 'c'])
  expect(sweepStale(m, 3_601_001)).toBe(1)           // b 过期；c 的 t 在未来，不删
  expect([...m.keys()]).toEqual(['c'])
})

test('AgentInfo 兼容缺字段和新增字段，缺失的计数不变成零', () => {
  const sparse = { id: 'a', description: 'old', extra: true }
  const a = adaptAgentInfo(sparse)
  expect(a.tokens).toBe(null)
  expect(a.desc).toBe('old')
  expect(a.live).toBe(true)
  expect(a.cols).toBe(120)
  const b = adaptAgentInfo({ ...sparse, label: 'new\nrow', tokenCount: 0, effort: 2,
    status: ' completed ', model: {}, contextWindowSize: '1000', columns: NaN })
  expect(b.tokens).toBe(0)
  expect(b.desc).toBe('new row')
  expect(b.effort).toBe('2')
  expect(b.windowSize).toBe(null)
  expect(b.live).toBe(false)
  expect(b.model).toBe('')
})

// ── 定时重画：宿主只在属性变化时重新询问 ──

test('the duration keeps counting while the readings stand still', async ($, on) => {
  const start = 1_700_005_000_000
  const clock = mock.clock(on, { now: start })
  on('ui.render', ($: any, e: any) => {
    const { Text } = $.ui.resolve(e)

    return Text({ children: strip(String(e.props.body ?? '')) })
  })
  const ui = await $.ui.mount({ ...row({ startTime: start - 75_000 }), surface: 'terminal' })
  const shown = async () => (await ui.find({ type: 'Text' }))?.text ?? ''

  expect(await shown()).toContain('1m15s')
  await clock.advance(5000)                          // 属性一个没变，只有时间在走
  expect(await shown()).toContain('1m20s')
  await clock.advance(5000)
  expect(await shown()).toContain('1m25s')
  await ui.unmount()
})

test('rows showing a duration share one pending repaint, others schedule none', async () => {
  const start = 1_700_005_100_000
  const [tick, render, , timers] = direct(start)
  await render({ id: 'done', status: 'completed', startTime: start - 1000 })
  await render({ id: 'untimed', startTime: undefined })
  expect(timers.waits).toEqual([])

  for (const id of ['a', 'b', 'a']) await render({ id, startTime: start - 1000 })
  expect(timers.waits).toEqual([5000])
  tick(5000)
  expect(timers.invalidated).toEqual(['ui.render'])

  await render({ id: 'a', startTime: start - 1000 }) // 重画问到还在走的行：续一次
  await render({ id: 'b', startTime: start - 1000 })
  expect(timers.waits).toEqual([5000, 5000])
  tick(5000)
  await render({ id: 'a', status: 'completed', startTime: start - 1000 })
  await render({ id: 'b', status: 'completed', startTime: start - 1000 })
  expect(timers.waits).toEqual([5000, 5000])         // 没有行在走时长了：不再续
})

// ── 嵌套行：columns 是顶层行的宽度，连接符每层占 2 列 ──

// 描述是一长串 ASCII，截断后整行恰好占满可用列数
const LONG = { description: 'x'.repeat(200), columns: 80, startTime: undefined }

test('a nested row gives up two columns for each level of its ancestors', async () => {
  const [, render] = direct(1_700_005_200_000)
  const width = async (id: string, parentId?: unknown) => dw((await render({ ...LONG, id, parentId }))!)

  expect(await width('grandchild', 'child')).toBe(78)   // 祖先还没画过：暂时只知道一层
  expect(await width('top')).toBe(80)
  expect(await width('child', 'top')).toBe(78)
  expect(await width('grandchild', 'child')).toBe(76)
  for (const none of ['', 5, {}, null]) expect(await width('odd', none)).toBe(80)
})

test('a looping parent chain still renders, and at least one column is left', async () => {
  const [, render] = direct(1_700_005_300_000)
  await render({ ...LONG, id: 'a', parentId: 'b' })
  await render({ ...LONG, id: 'b', parentId: 'a' })
  const looped = dw((await render({ ...LONG, id: 'a', parentId: 'b' }))!)
  expect(looped).toBeGreaterThan(0)
  expect(looped).toBeLessThan(80)
  // 层数扣完列数也不为负：只有状态的行还剩一个省略号，而不是整行退回引擎
  expect(await render({ ...LONG, id: 'a', parentId: 'b', columns: 3, status: 'failed' })).toBe('…')
})

test('parent links nobody has asked about for an hour are swept', async () => {
  const [tick, render] = direct(1_700_005_400_000)
  const leaf = { ...LONG, id: 'leaf', parentId: 'mid' }
  await render({ ...LONG, id: 'mid', parentId: 'top' })
  expect(dw((await render(leaf))!)).toBe(76)
  tick(3_700_000)
  expect(dw((await render(leaf))!)).toBe(78)
})

// ── 分层上色（12-16 用户裁定） ──
// 期望值里的转义序列手写：常量改了这里要跟着红，免得测试照抄实现。
const DIM = (t: string) => `\x1b[2m${t}\x1b[22m`
const GREY = (t: string) => `\x1b[90m${t}\x1b[39m`
const GREEN = (t: string) => `\x1b[32m${t}\x1b[39m`
const YELLOW = (t: string) => `\x1b[33m${t}\x1b[39m`
const CYAN = (t: string) => `\x1b[36m${t}\x1b[39m`
const RED = (t: string) => `\x1b[31m${t}\x1b[39m`
const RED_BOLD = (t: string) => `\x1b[1m\x1b[31m${t}\x1b[22m\x1b[39m`
const SEP = GREY('  — ')
const DOT = GREY(' · ')

// 按 SGR 码走一遍：返回结尾时仍未关闭的属性，以及是否出现过「在已开状态上再开同类属性」（漏色）
function sgrAudit(raw: string) {
  let intensity: string | null = null
  let fg: string | null = null
  let overlaps = 0
  for (const m of raw.matchAll(/\x1b\[([0-9;]*)m/g)) {
    for (const code of (m[1] || '0').split(';')) {
      if (code === '0') { intensity = null; fg = null }
      else if (code === '1' || code === '2') { if (intensity) overlaps++; intensity = code }
      else if (code === '22') intensity = null
      else if (code === '39') fg = null
      else if (/^(3[0-7]|9[0-7])$/.test(code)) { if (fg) overlaps++; fg = code }
      else throw new Error(`unexpected SGR ${code}`)
    }
  }

  return { open: [intensity, fg].filter(Boolean), overlaps }
}

test('a running row is coloured in layers and its plain text is unchanged', async () => {
  const start = 1_700_002_100_000
  const [tick, render, raw] = direct(start)
  const base = { id: 'col', description: 'work', startTime: start - 125_000 }
  await render({ ...base, tokenCount: 100_000 })
  tick(2000)
  const over = { ...base, startTime: start + 2000 - 125_000, tokenCount: 104_000 }
  expect(await raw(over)).toBe(
    'work' + SEP + DIM('opus-5-5 high') + DOT + DIM('tok 104k ') + CYAN('↑2.0k/s') + DOT
    + GREEN('ctx ') + DIM('剩89%') + DOT + DIM('2m05s'))
  expect(await render(over)).toBe('work  — opus-5-5 high · tok 104k ↑2.0k/s · ctx 剩89% · 2m05s')
})

test('context left turns yellow below 30 percent and red bold below 10, the warning sign stays below 20', async () => {
  const [, render, raw] = direct(1_700_002_200_000)
  const bare = { description: 'w', model: 'm', effort: undefined, startTime: undefined, contextWindowSize: 1_000_000 }
  const left = (n: number) => raw({ ...bare, tokenCount: (100 - n) * 10_000 })
  const tail = (n: number, pct: string) =>
    'w' + SEP + DIM('m') + DOT + DIM(`tok ${kfmt((100 - n) * 10_000)}`) + DOT + GREEN('ctx ') + pct
  expect(await left(31)).toBe(tail(31, DIM('剩31%')))
  expect(await left(30)).toBe(tail(30, DIM('剩30%')))
  expect(await left(29)).toBe(tail(29, YELLOW('剩29%')))
  expect(await left(20)).toBe(tail(20, YELLOW('剩20%')))
  expect(await left(19)).toBe(tail(19, YELLOW('剩19%⚠')))
  expect(await left(10)).toBe(tail(10, YELLOW('剩10%⚠')))
  expect(await left(9)).toBe(tail(9, RED_BOLD('剩9%⚠')))
  expect(await left(0)).toBe(tail(0, RED_BOLD('剩0%⚠')))
  expect(await render({ ...bare, tokenCount: 1_250_000 })).toContain('ctx 剩0%⚠')
})

test('the status tag is red for failures, yellow for waiting states, dim for the rest', async () => {
  const [, , raw] = direct(1_700_002_300_000)
  const bare = { description: 'w', model: 'm', effort: undefined, tokenCount: 0, startTime: undefined }
  const tagOf = async (status: string) => (await raw({ ...bare, status }))!.slice(('w' + SEP + DIM('m')).length + 1)
  expect(await tagOf('failed')).toBe(RED('[failed]'))
  expect(await tagOf('error')).toBe(RED('[error]'))
  expect(await tagOf('waiting')).toBe(YELLOW('[waiting]'))
  expect(await tagOf('pending')).toBe(YELLOW('[pending]'))
  expect(await tagOf('completed')).toBe(DIM('[completed]'))
  expect(await tagOf('killed')).toBe(DIM('[killed]'))
  expect(await tagOf('something-new')).toBe(DIM('[something-new]'))   // 未知状态名：次一级，不猜颜色
  // running 与空状态不加标签
  expect(await raw({ ...bare, status: 'running' })).toBe('w' + SEP + DIM('m'))
  // 仅有状态的行：没有前导空格；超长状态名截断后仍按原状态着色
  expect(await raw({ description: '', model: '', effort: undefined, tokenCount: 0, startTime: undefined,
    status: 'failed' })).toBe(RED('[failed]'))
  expect(await raw({ description: '', model: '', effort: undefined, tokenCount: 0, startTime: undefined,
    status: '上游自定义状态'.repeat(3), columns: 8 })).toBe(DIM('[上游…]'))
})

test('colour never changes widths: the plain text fits every column count', async () => {
  const start = 1_700_002_400_000
  const [tick, render, raw] = direct(start)
  const base = {
    id: 'wid', status: 'waiting', effort: 'xhigh', tokenCount: 900_000,
    startTime: start - 895_000, description: '审查并发写'.repeat(7),
  }
  await render(base)
  tick(5000)
  for (let columns = 1; columns <= 130; columns++) {
    const over = { ...base, columns, tokenCount: 905_000 }
    const body = await raw(over)
    if (body === null) continue
    expect(dw(strip(body))).toBeLessThanOrEqual(columns)
    expect(strip(body)).toBe(await render(over))
    // 着色只发生在我们切好的段上：转义序列从不进 dw / cut，也不会被截断在半截里
    expect(body).not.toMatch(/\x1b(?!\[(?:1|2|22|31|32|33|36|39|90)m)/)
    const { open, overlaps } = sgrAudit(body)
    expect(open).toEqual([])
    expect(overlaps).toBe(0)
  }
})

test('escapes from external text never reach the body, only our own sequences do', async () => {
  const [, , raw] = direct(1_700_002_500_000)
  const hostile = '\x1b[35mM\x1b[0m\x1b]8;;http://x\x07L\x1b[2J\x9b31m'
  const body = (await raw({
    description: `d${hostile}`, model: `m${hostile}`, effort: `e${hostile}`, status: `s${hostile}`,
    startTime: Date.now() - 5000, columns: 400,
  }))!
  // 去掉我们自己的 SGR 之后不能再剩任何 ESC / C1，外部序列的可见残片（'[35m' 等）原样留在文字里
  const rest = body.replace(/\x1b\[(?:1|2|22|31|32|33|36|39|90)m/g, '')
  expect(rest).not.toMatch(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/)
  expect(rest).toContain('d[35mM[0m]8;;http://xL[2J31m')
  // 外部的 35 / 0 / OSC 8 不会以转义形式出现；外部状态名里的 [0m 之类也不会让标签变色
  expect(body).not.toContain('\x1b[35m')
  expect(body).not.toContain('\x1b[0m')
  expect(body).not.toContain('\x1b]')
  expect(body.endsWith(DIM('[s[35mM[0m]8;;http://xL[2J31m]'))).toBe(true)
})

test('every coloured row ends closed and a plain row carries no escape at all', async () => {
  const start = 1_700_002_600_000
  const [tick, render, raw] = direct(start)
  const shapes: Record<string, unknown>[] = [
    {}, { status: 'failed' }, { status: 'pending' }, { status: 'completed', effort: undefined },
    { tokenCount: 960_000 }, { tokenCount: 995_000 }, { model: undefined, effort: undefined },
    { description: '', startTime: undefined }, { columns: 20 }, { columns: 6, status: 'failed' },
  ]
  await render({ id: 'cl', tokenCount: 100_000 })
  tick(3000)
  for (const shape of shapes) {
    const body = await raw({ id: 'cl', startTime: start - 90_000, ...shape })
    if (body === null) continue
    const { open, overlaps } = sgrAudit(body)
    expect(open).toEqual([])
    expect(overlaps).toBe(0)
    if (body.includes('\x1b')) expect(body).toMatch(/\x1b\[(?:22|39)m$/)
  }
  // 只有描述、没有任何别的段：没有着色段，也就一个转义都没有
  expect(await raw({ description: 'just text', model: '', effort: undefined, tokenCount: 0, startTime: undefined }))
    .toBe('just text')
})
