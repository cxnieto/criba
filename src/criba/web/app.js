import { lang, other, size, t } from './text.js'

const $ = s => document.querySelector(s)
const main = $('#main'), bar = $('#bar'), dialog = $('#dialog')
const names = { drive: 'Google Drive', onedrive: 'OneDrive', dropbox: 'Dropbox', box: 'Box', icloud: 'iCloud' }
const bins = { drive: 'https://drive.google.com/drive/trash', onedrive: 'https://onedrive.live.com/', dropbox: 'https://www.dropbox.com/deleted_files' }
const pairs = new Set(['twins', 'folders', 'photos', 'versions', 'inside', 'films'])
const order = ['folders', 'twins', 'inside', 'versions', 'films', 'photos', 'damaged', 'made', 'unpacked', 'installer', 'temp', 'zero', 'empty', 'blurry', 'shots', 'big', 'project']

/** Builds elements. Text always goes in as text, never as HTML: file names can hold anything. */
function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag)
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === false || v === null) continue
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v)
    else if (k === 'class') e.className = v
    else if (k in e && typeof v !== 'string') e[k] = v
    else e.setAttribute(k, v === true ? '' : v)
  }
  e.append(...kids.flat(9).filter(k => k !== null && k !== undefined && k !== false))
  return e
}

async function api(name, body = {}) {
  let r
  try { r = await fetch(`/api/${name}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }) } catch { throw new Error(t.gone) }
  const out = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(t.errors[out.error] ?? t.errors[Object.keys(t.errors).find(k => (out.error ?? '').includes(k))] ?? `${t.error}: ${out.error ?? r.status}`)
  return out
}
const say = (text, bad) => { const p = $('#live'); p.textContent = text; p.className = `show ${bad ? 'bad' : ''}`; clearTimeout(say.timer); say.timer = setTimeout(() => { p.className = '' }, 6000) }
const act = f => async e => { e?.preventDefault?.(); try { await f(e) } catch (x) { say(x.message, true) } }

let state, result = undefined, marks = new Set(), folders = new Set(), open = '', limit = 40, timer

// The sieve: every dot is a piece of what you keep. What you mark falls through.
function sieve(canvas) {
  const c = canvas.getContext('2d')
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches
  let dots = [], frame = 0, falling = 0, seen = 0
  const setup = () => {
    const ratio = Math.min(2, devicePixelRatio), w = canvas.clientWidth, h = canvas.clientHeight
    canvas.width = w * ratio; canvas.height = h * ratio
    c.setTransform(ratio, 0, 0, ratio, 0, 0)
    const gap = 17, line = Math.round(h * 0.6), rows = Math.floor((line - 14) / gap), cols = Math.floor(w / gap)
    dots = Array.from({ length: rows * cols }, (_, i) => { const x = gap / 2 + (i % cols) * gap + (Math.floor(i / cols) % 2 ? gap / 2 : 0), y = line - 13 - Math.floor(i / cols) * gap; return { x, home: y, y, order: Math.sin(i * 127.1) * 43758.5 % 1, delay: Math.abs(Math.sin(i * 7.7)) * 14, to: h - 8 - Math.abs(Math.sin(i * 3.3)) * (h - line - 26) } })
    dots.sort((a, b) => a.order - b.order)
    draw.line = line; draw.w = w; draw.h = h
  }
  const draw = () => {
    frame = 0
    c.clearRect(0, 0, draw.w, draw.h)
    let moving = false
    dots.forEach((d, i) => {
      const goal = i < falling ? d.to : d.home
      const step = still ? 1 : 0.14
      if (Math.abs(goal - d.y) > 0.4) { d.y += (goal - d.y) * step; moving = true } else d.y = goal
      c.fillStyle = d.y > draw.line ? '#e2492b' : i < seen ? '#f0a48f' : '#a9b9cb'
      c.beginPath(); c.arc(d.x, d.y, 5, 0, 7); c.fill()
    })
    c.strokeStyle = '#10233b'; c.lineWidth = 3; c.lineCap = 'round'
    c.beginPath(); for (let x = 5; x < draw.w; x += 17) { c.moveTo(x, draw.line); c.lineTo(x + 6, draw.line) } c.stroke()
    if (moving) frame = requestAnimationFrame(draw)
  }
  const go = () => { frame ||= requestAnimationFrame(draw) }
  setup()
  new ResizeObserver(() => { if (canvas.isConnected && canvas.clientWidth !== draw.w) { setup(); go() } }).observe(canvas)
  go()
  const count = x => (x > 0 ? Math.max(1, Math.round(x * dots.length)) : 0)
  return { set(part, could) { falling = count(part); seen = Math.max(falling, count(could)); go() }, wave() { falling = Math.round((Math.sin(performance.now() / 700) + 1) * 0.09 * dots.length); go() } }
}

// Places

function chooseClient() {
  let text = ''
  const name = el('input', { required: true, maxlength: '40', placeholder: t.whose })
  const file = el('input', { type: 'file', accept: '.json,application/json', required: true, onchange: async () => { text = await file.files[0]?.text() ?? '' } })
  show(t.google, el('p', {}, t.googleWhy), el('ol', {}, t.googleSteps.map(s => el('li', {}, s))), el('p', {}, el('a', { href: 'https://console.cloud.google.com/apis/library/drive.googleapis.com', target: '_blank', rel: 'noreferrer' }, t.console)), el('p', { class: 'soft' }, t.googleNote),
    el('form', { onsubmit: act(async () => { await api('add_account', { service: 'drive', name: name.value, client: text }); dialog.close(); await refresh() }) }, el('label', {}, t.connectName, name), el('label', {}, t.file, file), el('button', { class: 'main' }, t.connect('Google Drive'))))
}
function askName(service) {
  const name = el('input', { required: true, maxlength: '40', placeholder: t.whose })
  show(t.connect(names[service]), !state.rclone && el('p', {}, t.preparing), el('form', { onsubmit: act(async () => { await api('add_account', { service, name: name.value }); dialog.close(); await refresh() }) }, el('label', {}, t.connectName, name), el('button', { class: 'main' }, t.connect(names[service]))))
}
function show(title, ...kids) {
  dialog.onkeydown = null
  dialog.replaceChildren(el('div', {}, el('h2', {}, title), ...kids.filter(Boolean), el('button', { class: 'link close', type: 'button', onclick: () => dialog.close() }, t.close)))
  if (!dialog.open) dialog.showModal()
}

function home() {
  bar.hidden = true
  const path = el('input', { placeholder: t.folderHint, 'aria-label': t.folder })
  const see = el('input', { type: 'checkbox', checked: true }), cloud = el('input', { type: 'checkbox' })
  const addFolder = (p, name) => act(async () => { await api('add_folder', { path: p, name }); await refresh() })
  const quick = state.folders.filter(f => !state.sources.some(s => s.kind === 'folder' && f.path.toLowerCase().startsWith(s.root.toLowerCase())))
  const w = state.work
  const canvas = el('canvas', { 'aria-hidden': 'true' })
  main.replaceChildren(
    el('section', { class: 'intro' }, el('h1', {}, t.title), el('p', {}, t.lead), canvas),
    state.unfinished && el('section', { class: 'resume' }, el('p', {}, el('b', {}, t.halfway), ' ', t.halfwayNote), el('button', { class: 'main', type: 'button', onclick: act(async () => { await api('start', { resume: true }); await refresh() }) }, t.resume)) || '',
    el('div', { class: 'setup' }, el('section', {},
      el('h2', {}, t.places),
      !state.sources.length && el('p', { class: 'soft' }, t.noPlaces),
      el('ul', { class: 'places' }, state.sources.map(s => el('li', {}, el('span', { class: `tag ${s.service}` }, names[s.service] ?? t.folder.split(' ').at(-1)), el('span', { class: 'who' }, el('b', {}, s.name, s.look_only && el('small', {}, ` (${t.readOnly})`)), el('small', {}, s.missing ? t.missing : s.kind === 'account' ? t.account : s.root)), s.id === state.main ? el('span', { class: 'is-main' }, t.main) : el('button', { class: 'link', type: 'button', onclick: act(async () => { await api('set_main', { id: s.id }); await refresh() }) }, t.makeMain), el('button', { class: 'link', type: 'button', 'aria-label': `${s.look_only ? t.lookOnlyOff : t.lookOnly}: ${s.name}`, onclick: act(async () => { await api('look_only', { id: s.id, on: !s.look_only }); await refresh() }) }, s.look_only ? t.lookOnlyOff : t.lookOnly), s.kind === 'account' && el('button', { class: 'link', type: 'button', onclick: act(async () => { await api('reconnect', { id: s.id }); await refresh() }) }, t.reconnect), el('button', { class: 'link', type: 'button', 'aria-label': `${t.remove}: ${s.name}`, onclick: act(async () => { await api('drop', { id: s.id }); await refresh() }) }, t.remove)))),
      w.kind === 'connect' && el('p', { class: `work ${w.error ? 'bad' : ''}` }, w.error ? `${w.name}: ${t.errors[w.error] ?? t.errors[Object.keys(t.errors).find(k => w.error.includes(k))] ?? w.error}` : `${w.name}: ${t.connecting}`),
      state.suggested.length + quick.length > 0 && el('h3', {}, t.found),
      el('div', { class: 'chips' }, state.suggested.map(s => el('button', { type: 'button', class: 'chip cloud', onclick: addFolder(s.root, s.name) }, s.name)), quick.map(f => el('button', { type: 'button', class: 'chip', onclick: addFolder(f.path, f.name) }, f.name))),
      el('h3', {}, t.folder),
      el('form', { class: 'path', onsubmit: act(async () => { await api('add_folder', { path: path.value }); await refresh() }) }, path, el('button', { class: 'plain' }, t.add)),
      el('h3', {}, t.accounts), el('p', { class: 'soft' }, t.accountsHint),
      el('div', { class: 'chips' }, el('button', { type: 'button', class: 'chip', onclick: () => askName('onedrive') }, 'OneDrive'), el('button', { type: 'button', class: 'chip', onclick: chooseClient }, 'Google Drive'), el('button', { type: 'button', class: 'chip', onclick: () => askName('dropbox') }, 'Dropbox'))),
      el('aside', {}, el('h2', {}, t.how), el('div', { class: 'options' }, el('label', {}, see, t.photos), el('label', {}, cloud, el('span', {}, t.cloud, el('small', {}, t.cloudHint)))),
      el('button', { class: 'main big', type: 'button', disabled: !state.sources.some(s => !s.missing), onclick: act(async () => { await api('start', { photos: see.checked, open_cloud: cloud.checked }); await refresh() }) }, t.go), el('p', { class: 'below' }, el('button', { class: 'link', type: 'button', onclick: act(history) }, t.history), el('button', { class: 'link', type: 'button', onclick: act(report) }, t.report), state.quiet > 0 && el('button', { class: 'link', type: 'button', onclick: act(async () => { await api('unhush'); await refresh() }) }, t.hidden(state.quiet)), el('a', { href: 'https://github.com/cxnieto/criba/releases', target: '_blank', rel: 'noreferrer' }, `Criba ${state.version}`)))))
  sieve(canvas).set(0.12, 0.2)
  clearTimeout(timer)
  if (w.kind === 'connect' && !w.error) timer = setTimeout(async () => { const before = JSON.stringify(state); state = await api('state').catch(() => state); if (JSON.stringify(state) !== before) home(); else timer = setTimeout(refresh, 1500) }, 1500)
}

// Looking

let net
function looking() {
  bar.hidden = true
  const s = state.scan
  if (!$('.looking')) {
    const canvas = el('canvas', { 'aria-hidden': 'true' })
    main.replaceChildren(el('section', { class: 'looking' }, canvas, el('h1', {}), el('progress', { max: 1, 'aria-label': t.progress }), el('p', {}), el('p', { class: 'sofar' }), el('div', { class: 'pair' }, el('button', { class: 'plain enough', type: 'button', hidden: true, onclick: act(() => api('enough')) }, t.enough), el('button', { class: 'link', type: 'button', onclick: act(() => api('stop')) }, t.stop))))
    net = sieve(canvas)
  }
  $('.looking h1').textContent = t.steps[s.step] ?? ''
  if (looking.step !== s.step) { looking.step = s.step; looking.since = performance.now(); looking.from = s.done }
  const p = $('.looking progress')
  if (s.total) p.value = s.done / s.total
  else p.removeAttribute('value')
  $('.looking p').textContent = s.step === 'read' ? `${size(s.done)} ${t.of} ${size(s.total)}` : s.done ? `${t.files(s.done)}${s.total ? ` ${t.of} ${s.total.toLocaleString(lang)}` : ''}` : ''
  const share = s.total ? s.done / s.total : 0, spent = (performance.now() - looking.since) / 1000
  if (spent > 4 && share > 0.04 && share < 1) $('.looking p').textContent += ` · ${t.remaining(spent * (s.total - s.done) / Math.max(1, s.done - looking.from))}`
  $('.sofar').replaceChildren(...(s.found?.copies ? [t.sofar(s.found.copies), ' ', el('b', {}, size(s.found.size))] : []))
  $('.enough').hidden = s.step !== 'open'
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) net.wave()
  clearTimeout(timer)
  timer = setTimeout(refresh, 400)
}

// What was found

const file = i => { const [source, path, bytes, when, far, mine] = result.entries[i]; return { source, path, bytes, when, far, mine } }
const place = id => state.sources.find(s => s.id === id)
const day = new Intl.DateTimeFormat(lang, { dateStyle: 'medium' })
const total = ids => ids.reduce((a, i) => a + file(i).bytes, 0)
const parts = g => (g.kind === 'folders' ? g.sets : g.entries.map(i => [i]))
const gone = p => p.length > 0 && p.every(i => marks.has(i))
/** What needs a look by a person is not counted as if it were surely left over. */
const could = g => (['project', 'damaged', 'blurry', 'shots', 'big'].includes(g.kind) ? 0 : g.careful.length ? total(g.entries.filter(i => i !== g.keep && !g.careful.includes(i))) : g.size)
const key = f => JSON.stringify(f)

function toggle(g, part) {
  if (gone(part)) part.forEach(i => marks.delete(i))
  else {
    if (pairs.has(g.kind) && parts(g).every(p => p === part || gone(p))) return say(t.one, true)
    part.forEach(i => file(i).mine && marks.add(i))
  }
  paint()
}
function markKind(kind, on) {
  for (const g of result.groups.filter(g => g.kind === kind)) {
    if (kind === 'empty') { on ? folders.add(key(g.folders[0])) : folders.delete(key(g.folders[0])); continue }
    parts(g).forEach((p, k) => p.forEach(i => { if (on && file(i).mine && !(pairs.has(kind) && (kind === 'folders' ? k === 0 : i === g.keep)) && !g.careful.includes(i)) marks.add(i); else marks.delete(i) }))
  }
  paint()
}

function results(reload) {
  if (reload) { marks = new Set(); folders = new Set(); limit = 40 }
  const kinds = order.map(k => ({ k, list: result.groups.filter(g => g.kind === k).sort((a, b) => b.size - a.size) })).filter(x => x.list.length)
  if (!kinds.some(x => x.k === open)) open = kinds[0]?.k ?? ''
  const all = Object.values(result.sizes).reduce((a, s) => a + s.size, 0), files = Object.values(result.sizes).reduce((a, s) => a + s.files, 0)
  const save = kinds.reduce((a, x) => a + x.list.reduce((b, g) => b + could(g), 0), 0)
  const canvas = el('canvas', { 'aria-hidden': 'true' })
  const notes = [...Object.entries(result.errors).map(([id, e]) => t.failed(place(id)?.name, t.errors[e] ?? e)), ...(result.info.mirrors ?? []).map(([a, b]) => t.mirror(place(a).name, place(b).name)), ...Object.entries(result.about).filter(([, a]) => a.trashed > 50e6).map(([id, a]) => t.trashFull(place(id).name, size(a.trashed))), result.info.projects > 0 && t.projects(result.info.projects), result.info.opened?.far > 0 && t.far(result.info.opened.far), result.info.closed > 0 && t.closedFolders(result.info.closed), result.info.left > 0 && t.unopened(result.info.left)].filter(Boolean)
  main.replaceChildren(
    el('section', { class: 'summary' }, el('div', {}, el('h1', {}, save ? el('span', {}, el('b', {}, size(save)), ` ${t.recover}`) : kinds.length ? t.almost : t.clean), el('p', {}, `${t.looked} ${t.files(files)}, ${size(all)}. ${result.info.opened ? t.opened(result.info.opened) : ''}`), el('p', {}, el('button', { class: 'link', type: 'button', onclick: act(async () => { await api('start', { photos: true }); await refresh() }) }, result.info.left > 0 ? t.keepOpening : t.again), ' ', el('button', { class: 'link', type: 'button', onclick: () => { result = null; home() } }, t.back), ' ', el('button', { class: 'link', type: 'button', onclick: act(() => space()) }, t.space))), canvas),
    el('div', { id: 'deeper' }), notes.length > 0 && el('ul', { class: 'notes' }, notes.map(n => el('li', {}, n))) || '',
    el('div', { class: 'found' }, el('nav', {}, kinds.map(({ k, list }) => el('button', { type: 'button', 'data-kind': k, 'aria-current': k === open ? 'true' : undefined, onclick: () => { open = k; limit = 40; results(); $('.list h2').scrollIntoView({ block: 'nearest' }) } }, el('span', {}, t.kinds[k][0]), el('b', {}, k === 'empty' ? String(list.length) : size(list.reduce((a, g) => a + g.size, 0)))))),
      open && el('section', { class: `list ${open}` }, list(kinds.find(x => x.k === open).list))))
  net = sieve(canvas)
  net.all = all
  net.save = save
  deeper()
  paint()
}

/** What takes longer is offered apart, and goes on while the results are already here. */
function deeper() {
  const spot = $('#deeper'), x = state.scan?.extra ?? {}, left = Object.entries(result.later ?? {})
  if (!spot) return
  clearTimeout(timer)
  if (x.step !== undefined && !x.end) {
    if (!$('#deeper progress')) spot.replaceChildren(el('section', { class: 'deeper' }, el('div', {}, el('h2', {}), el('p', {})), el('progress', { max: 1, 'aria-label': t.progress }), el('button', { class: 'link', type: 'button', onclick: act(() => api('stop')) }, t.stop)))
    $('#deeper h2').textContent = t.deeperSteps[x.step] ?? t.deeper
    $('#deeper p').textContent = x.total ? `${x.done.toLocaleString(lang)} ${t.of} ${x.total.toLocaleString(lang)}. ${t.meanwhile}` : t.meanwhile
    $('#deeper progress').value = x.total ? x.done / x.total : 0
    timer = setTimeout(async () => {
      try { state = await api('state') } catch (e) { return say(e.message, true) }
      if (state.scan?.extra?.end) {
        const before = result.groups.length, x = state.scan.extra
        result = await api('result')
        const y = scrollY
        results(); scrollTo(0, y)
        return say(x.error ? t.error : x.step === 'locked' ? t.unlocked(x.opened) : t.deeperDone(Math.max(0, result.groups.length - before)), x.error)
      }
      if (result) deeper()
    }, 600)
    return
  }
  const slow = left.filter(([k]) => k !== 'locked'), locked = result.later?.locked
  if (!left.length) return spot.replaceChildren()
  const word = el('input', { type: 'password', required: true, autocomplete: 'off', placeholder: t.password, 'aria-label': t.password })
  spot.replaceChildren(el('section', { class: 'deeper' }, slow.length > 0 && el('div', { class: 'offer' }, el('div', {}, el('h2', {}, t.deeper), el('ul', {}, slow.map(([k, n]) => el('li', {}, t.laters[k](n))))), el('button', { class: 'dark', type: 'button', onclick: act(async () => { await api('deeper'); state = await api('state'); deeper() }) }, t.lookDeeper)),
    locked > 0 && el('form', { class: 'offer', onsubmit: act(async () => { await api('deeper', { keys: [word.value] }); state = await api('state'); deeper() }) }, el('div', {}, el('h3', {}, t.laters.locked(locked)), el('small', {}, t.passwordNote)), el('span', { class: 'path' }, word, el('button', { class: 'plain' }, t.unlock)))))
}

function list(groups) {
  const [title, note] = t.kinds[open]
  const shown = groups.slice(0, limit)
  return [
    el('h2', {}, title), el('p', { class: 'soft' }, note),
    open !== 'project' && el('p', { class: 'marking' }, groups.some(g => g.careful.length < g.entries.length - 1 || !pairs.has(open)) && el('button', { class: 'plain', type: 'button', onclick: () => markKind(open, true) }, ['versions', 'photos', 'inside', 'damaged', 'films'].includes(open) ? t.markSafe : pairs.has(open) ? t.markAll : t.markThese), el('button', { class: 'link', type: 'button', onclick: () => markKind(open, false) }, t.unmark), careful(groups) > 0 && el('small', {}, t.look(careful(groups)))),
    el('ul', { class: 'groups' }, shown.map(group)),
    groups.length > limit && el('button', { class: 'plain', type: 'button', onclick: () => { limit += 80; const y = scrollY; results(); scrollTo(0, y) } }, t.more(groups.length - limit))
  ]
}

const careful = groups => groups.reduce((a, g) => a + g.careful.length, 0)
const note = (g, i) => { const n = g.notes[i]; return n && el('small', { class: `note ${g.careful.includes(i) || n[0] === 'shorter' ? 'look' : ''}` }, t.notes[n[0]](...n.slice(1))) }
const hush = g => el('button', { class: 'link', type: 'button', onclick: act(async () => { await api('hush', { id: g.id }); g.entries.forEach(i => marks.delete(i)); result.groups = result.groups.filter(x => x !== g); state.quiet++; const y = scrollY; results(); scrollTo(0, y); say(t.hushed) }) }, t.hush)
const opener = body => el('button', { class: 'link', type: 'button', onclick: act(() => api('show', body)) }, t.show)
const where = (sid, path) => el('span', { class: 'where' }, el('span', { class: `tag ${place(sid).service}` }, place(sid).name), el('span', { class: 'at' }, path))
const local = sid => place(sid).kind === 'folder'

function group(g) {
  if (g.kind === 'project') return el('li', { class: 'group' }, el('h3', {}, g.title.split('/').at(-1), ' ', el('small', {}, size(g.size))), g.folders.map(([sid, f]) => el('div', { class: 'row' }, where(sid, f), local(sid) && opener({ folder: [sid, f] }))))
  if (g.kind === 'empty') { const k = key(g.folders[0]); const [sid, f] = g.folders[0]; return el('li', { class: 'group single' }, el('label', { class: 'row', 'data-folder': k }, el('input', { type: 'checkbox', checked: folders.has(k), onchange: () => { folders.has(k) ? folders.delete(k) : folders.add(k); paint() } }), where(sid, f))) }
  const some = parts(g)
  const box = (p, body, extra) => el('div', { class: 'row', 'data-part': p.join() }, el('label', {}, el('input', { type: 'checkbox', onchange: e => { toggle(g, p); e.target.checked = gone(p) } }), body), extra)
  const facts = f => el('small', {}, [size(f.bytes), f.when ? day.format(f.when * 1000) : '', f.far && t.onlyCloud, !f.mine && (place(f.source).look_only ? t.readOnly : t.notMine)].filter(Boolean).join(', '))
  if (g.kind === 'made') return el('li', { class: 'group single' }, box(g.entries, el('span', { class: 'body' }, where(...g.folders[0]), el('small', {}, `${size(g.size)}, ${t.files(g.entries.length)}`))))
  if (g.kind === 'folders') return el('li', { class: 'group' }, el('h3', {}, g.title, ' ', el('small', {}, `${size(total(some[0]))}, ${t.files(some[0].length)}`)), some.map((p, k) => box(p, el('span', { class: 'body' }, where(...g.folders[k])), [state_(p), local(g.folders[k][0]) && opener({ folder: g.folders[k] })])))
  if (g.kind === 'photos' || g.kind === 'blurry' || g.kind === 'shots') return el('li', { class: `group pictures ${some.length === 1 ? 'one' : ''}` }, some.map(p => { const f = file(p[0]); return el('div', { class: 'picture', 'data-part': p.join() }, el('label', { title: f.path }, el('input', { type: 'checkbox', onchange: e => { toggle(g, p); e.target.checked = gone(p) } }), el('img', { src: `/thumb/${p[0]}`, alt: f.path.split('/').at(-1), loading: 'lazy' }), some.length > 1 && state_(p)), el('b', {}, f.path.split('/').at(-1)), note(g, p[0]), facts(f), el('span', { class: 'does' }, el('button', { class: 'link', type: 'button', onclick: () => large(g, p[0]) }, t.big), local(f.source) && opener({ id: p[0] }))) }), some.length > 1 && el('p', { class: 'foot' }, el('span', { class: 'soft' }, t.why[g.why]), hush(g)))
  const rows = some.map(p => { const f = file(p[0]); return box(p, el('span', { class: 'body' }, where(f.source, f.path), facts(f), note(g, p[0])), [some.length > 1 && state_(p), g.kind === 'versions' && p[0] !== g.keep && !['by_name', 'scan'].includes(g.notes[p[0]]?.[0]) && el('button', { class: 'link', type: 'button', onclick: act(() => compare(p[0], g.keep)) }, t.compare), local(f.source) && opener({ id: p[0] })]) })
  return some.length > 1 ? el('li', { class: 'group' }, el('h3', {}, g.title), el('p', { class: 'foot' }, el('span', { class: 'soft' }, g.kind === 'twins' && !g.sure ? t.unsure : t.why[g.why] ?? ''), hush(g)), rows) : el('li', { class: 'group single' }, rows)
}
const state_ = p => el('span', { class: 'state', 'data-state': p.join() })

/** Boxes with the area of what they weigh, as square as they can be (Bruls, Huizing and van Wijk, 2000). */
function boxes(items, w, h) {
  const all = items.reduce((a, i) => a + i.size, 0), out = []
  let x = 0, y = 0, left = [w, h], k = 0
  while (k < items.length) {
    const short = Math.min(...left)
    let row = [], sum = 0, worst = Infinity
    while (k + row.length < items.length) {
      const area = items[k + row.length].size / all * w * h, next = sum + area
      const sizes = [...row, area], bad = Math.max(...sizes.map(a => Math.max(short ** 2 * a / next ** 2, next ** 2 / (short ** 2 * a))))
      if (row.length && bad > worst) break
      row = sizes; sum = next; worst = bad
    }
    const deep = sum / short, across = left[0] >= left[1]
    let along = 0
    for (const area of row) {
      const long = area / deep
      out.push({ ...items[k++], box: across ? [x, y + along, deep, long] : [x + along, y, long, deep] })
      along += long
    }
    if (across) { x += deep; left = [left[0] - deep, left[1]] } else { y += deep; left = [left[0], left[1] - deep] }
  }
  return out
}

/** Where the space is. Each box is a folder or a file, and the red part is what is left over in it. */
async function space(source, path = '') {
  const found = await api('space', { source, path })
  const steps = path ? path.split('/') : []
  const crumb = (text, go) => el('button', { class: 'link', type: 'button', onclick: act(go) }, text)
  const trail = el('p', { class: 'trail' }, source === undefined ? el('b', {}, t.allPlaces) : [crumb(t.allPlaces, () => space()), ...['', ...steps].map((_, k, a) => { const text = k ? steps[k - 1] : place(source).name; return [' / ', k === a.length - 1 ? el('b', {}, text) : crumb(text, () => space(source, steps.slice(0, k).join('/')))] })])
  const all = found.items.map(([name, bytes, files, inside, extra]) => ({ name, size: bytes, files, inside, extra }))
  // A box too thin to see goes with the rest, which gets at least that much.
  const least = found.size * 0.002, items = all.filter(i => i.size >= least), thin = all.filter(i => i.size < least)
  const few = thin.length + (found.rest?.count ?? 0)
  if (few) items.push({ name: t.smaller(few), size: Math.max(least, thin.reduce((a, i) => a + i.size, found.rest?.size ?? 0)), files: 0, inside: false, extra: 0 })
  const shape = innerWidth < 640 ? [3, 4] : [16, 8]
  const map = el('div', { class: 'space', style: `aspect-ratio: ${shape[0]} / ${shape[1]}` }, boxes(items, ...shape).map(i => {
    const [x, y, w, h] = i.box, name = source === undefined ? place(i.name).name : i.name
    const share = Math.round(i.extra / i.size * 100), tiny = w * h < shape[0] * shape[1] * 0.012 || w < shape[0] * 0.05
    const says = `${name}: ${size(i.size)}${i.files > 1 ? `, ${t.files(i.files)}` : ''}${share ? `. ${t.surplus(share)}` : ''}`
    return el(i.inside ? 'button' : 'div', { type: i.inside && 'button', title: says, 'aria-label': i.inside && says, class: `${i.inside ? 'in' : ''} ${tiny ? 'tiny' : ''}`, style: `left: ${x / shape[0] * 100}%; top: ${y / shape[1] * 100}%; width: ${w / shape[0] * 100}%; height: ${h / shape[1] * 100}%; --extra: ${share}%`, onclick: i.inside && act(() => (source === undefined ? space(i.name) : space(source, [...steps, i.name].join('/')))) }, !tiny && [el('b', {}, name), el('small', {}, size(i.size))])
  }))
  dialog.className = 'wide'
  show(t.space, trail, items.length ? map : el('p', { class: 'soft' }, t.emptyHere), el('p', { class: 'soft' }, `${size(found.size)}. ${t.spaceNote}`))
  dialog.querySelector('.space button')?.focus({ preventScroll: true })
}

/** The same photos, large and one after another in the same spot, so that the eye catches what changes. */
function large(g, i) {
  const f = file(i), at = g.entries.indexOf(i), go = d => large(g, g.entries[(at + d + g.entries.length) % g.entries.length])
  dialog.className = 'wide'
  dialog.replaceChildren(el('div', {}, el('img', { src: `/photo/${i}`, alt: f.path.split('/').at(-1) }), el('p', {}, el('b', {}, f.path.split('/').at(-1)), ' ', el('small', {}, size(f.bytes))), note(g, i), el('div', { class: 'pair' }, g.entries.length > 1 && [el('button', { class: 'plain', type: 'button', onclick: () => go(-1) }, t.before), el('button', { class: 'plain', type: 'button', onclick: () => go(1) }, t.next)], el('button', { class: 'main', type: 'button', onclick: () => dialog.close() }, t.close))))
  dialog.onkeydown = e => { if (e.key === 'ArrowRight') go(1); if (e.key === 'ArrowLeft') go(-1) }
  if (!dialog.open) dialog.showModal()
}
async function compare(a, b) {
  const { only, changed } = await api('compare', { ids: [a, b] })
  dialog.className = 'wide'
  show(t.compare, only[0].length + only[1].length + changed.length === 0 ? el('p', {}, t.sameWords) : '',
    changed.length > 0 && el('section', { class: 'changed' }, el('h3', {}, t.changed(changed.length)), el('p', { class: 'legend' }, el('del', {}, file(a).path.split('/').at(-1)), ' ', el('ins', {}, file(b).path.split('/').at(-1))), el('ul', {}, changed.map(c => el('li', {}, c.facts.map(f => el('span', { class: 'fact' }, t.facts[f])), c.parts.map(([who, words]) => [el(['span', 'del', 'ins'][who], {}, words), ' ']))))),
    only[0].length + only[1].length > 0 && el('div', { class: 'two' }, [a, b].map((i, k) => el('section', {}, el('h3', {}, t.onlyHere(file(i).path.split('/').at(-1))), only[k].length ? el('ul', {}, only[k].map(x => el('li', {}, x))) : el('p', { class: 'soft' }, t.nothingOnly)))))
}

const back = async items => { const x = await api('restore', { items }); result = null; return x }
const day_ = new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short' })
async function history() {
  const { files } = await api('history')
  dialog.className = 'wide'
  show(t.history, files.length ? el('ul', { class: 'left tall' }, files.map(f => el('li', { class: 'row' }, el('span', { class: 'body' }, el('span', { class: 'at' }, f.path), el('small', {}, `${f.source}, ${size(f.size)}, ${day_.format(f.when * 1000)}`)), f.back ? el('small', {}, t.isBack) : f.local ? el('button', { class: 'plain', type: 'button', onclick: act(async () => { const x = await back([f.n]); x.failed.length ? say(t.errors[x.failed[0][1]] ?? x.failed[0][1], true) : await history() }) }, t.restore) : bins[f.service] ? el('a', { href: bins[f.service], target: '_blank', rel: 'noreferrer' }, t.inCloud) : el('small', {}, t.inCloud)))) : el('p', {}, t.noHistory))
}
async function report() {
  const { text } = await api('report')
  show(t.report, el('p', {}, t.reportLead), el('pre', {}, text), el('div', { class: 'pair' }, el('a', { href: 'https://github.com/cxnieto/criba/issues/new', target: '_blank', rel: 'noreferrer' }, t.where), el('button', { class: 'main', type: 'button', onclick: async e => { try { await navigator.clipboard.writeText(text); e.target.textContent = t.copied } catch { getSelection().selectAllChildren(document.querySelector('dialog pre')) } } }, t.copyReport)))
}

/** Repeats the marks on what is already on the page. */
function paint() {
  for (const e of document.querySelectorAll('[data-part]')) {
    const out = gone(e.dataset.part.split(',').map(Number))
    e.classList.toggle('out', out)
    e.querySelector('input').checked = out
  }
  for (const e of document.querySelectorAll('[data-state]')) e.textContent = gone(e.dataset.state.split(',').map(Number)) ? t.goes : t.keep
  for (const e of document.querySelectorAll('[data-folder]')) { e.classList.toggle('out', folders.has(e.dataset.folder)); e.querySelector('input').checked = folders.has(e.dataset.folder) }
  const bytes = total([...marks])
  net?.set(net.all ? bytes / net.all : 0, net.all ? net.save / net.all : 0)
  bar.hidden = !result.groups.length
  bar.replaceChildren(el('span', {}, marks.size + folders.size ? el('span', {}, el('b', {}, size(bytes)), ` ${t.marked}`, el('small', {}, t.files(marks.size))) : t.nothing), el('button', { class: 'main', type: 'button', disabled: !(marks.size + folders.size), onclick: confirm }, t.send))
}

function confirm() {
  const by = new Map()
  for (const i of marks) { const f = file(i); by.set(f.source, (by.get(f.source) ?? 0) + f.bytes) }
  show(t.sure(t.files(marks.size), size(total([...marks]))), el('ul', { class: 'sums' }, [...by].map(([id, n]) => el('li', {}, el('span', {}, place(id).name), el('b', {}, size(n))))), folders.size > 0 && el('p', {}, t.sureEmpty(folders.size)), el('p', {}, t.sureText), [...by.keys()].some(id => place(id).service !== 'none') && el('p', {}, t.sureShared),
    el('div', { class: 'pair' }, el('button', { class: 'plain', type: 'button', onclick: () => dialog.close() }, t.cancel), el('button', { class: 'main', type: 'button', onclick: act(async () => { await api('take', { entries: [...marks], folders: [...folders].map(f => JSON.parse(f)) }); dialog.close(); taking() }) }, t.yes)))
}

async function taking() {
  bar.hidden = false
  state = await api('state').catch(e => { say(e.message, true); return state })
  const w = state.work
  if (!w.end) {
    bar.replaceChildren(el('span', {}, `${t.working}: ${w.done.toLocaleString(lang)} ${t.of} ${w.total.toLocaleString(lang)}`), el('progress', { max: w.total || 1, value: w.done }))
    return setTimeout(taking, 300)
  }
  result = await api('result')
  results(true)
  show(t.done(size(w.size)), el('p', {}, t.doneNote), w.clouds.filter(c => bins[c]).length > 0 && el('p', {}, w.clouds.filter(c => bins[c]).map((c, i) => [i ? ', ' : `${t.emptied} `, el('a', { href: bins[c], target: '_blank', rel: 'noreferrer' }, names[c])])), w.kept.length > 0 && el('p', {}, t.left), w.kept.length > 0 && el('ul', { class: 'left' }, w.kept.slice(0, 200).map(k => el('li', {}, k.path, el('small', {}, t.reasons[k.why] ?? k.why)))), el('div', { class: 'pair' }, w.files > 0 && el('button', { class: 'plain', type: 'button', onclick: act(async () => { const { files } = await api('history'); const x = await back(files.filter(f => f.local && !f.back).slice(0, w.files).map(f => f.n)); await api('start', { photos: true }); await refresh(); show(t.undone(x.done), x.failed.length > 0 && el('p', {}, t.undoFail), x.failed.length > 0 && el('ul', { class: 'left' }, x.failed.map(([p, why]) => el('li', {}, p, el('small', {}, t.errors[why] ?? why))))) }) }, t.undoAll), el('button', { class: 'main', type: 'button', onclick: () => dialog.close() }, t.ok)))
  $('.close').remove()
}

async function refresh() {
  try { state = await api('state') } catch (e) { return say(e.message, true) }
  const step = state.scan?.step
  if (['list', 'read', 'open', 'think'].includes(step)) { if (result !== null) $('#live').className = ''; result = null; return looking() }
  if (step === 'ready') { const first = !result; result ??= await api('result'); return results(first) }
  if (step === 'stopped') say(t.stopped)
  if (step === 'failed') say(`${t.error}: ${state.scan.error}`, true)
  home()
}

document.documentElement.lang = lang
$('#lang').textContent = t.lang
$('#lang').onclick = other
dialog.addEventListener('close', () => { dialog.className = '' })
setInterval(() => { void fetch('/api/ping', { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' }).catch(() => {}) }, 20_000)
dialog.addEventListener('pointerdown', e => { if (e.target === dialog) dialog.close() })
await refresh()
