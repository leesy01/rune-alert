'use strict';
// 앱(dashboard.py)이 보내는 칸별 값을 S 에 담고, 바뀐 칸만 다시 그린다.
const S = {}, $ = q => document.querySelector(q);
const host = window.chrome && chrome.webview;
const send = (act, data) => host && host.postMessage({do: act, ...data});
const esc = t => String(t ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const WD = '일월화수목금토';
const put = (q, html) => { const el = $(q); if (el._h !== html) { el._h = html; el.innerHTML = html; } return el; };

// ---- 글자
const clock = s => { s = Math.max(0, Math.round(s)); return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
const hm = s => `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}`;
const hours = s => { const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return h ? `${h}시간 ${m}분` : `${m}분`; };
const span = s => s < 60 ? `${s}초` : `${s / 60}분`;
const korean = n => { const jo = Math.floor(n / 1e12), eok = Math.floor(n % 1e12 / 1e8), man = Math.floor(n % 1e8 / 1e4); return jo ? `${jo}조${eok ? ` ${eok.toLocaleString()}억` : ''}` : eok ? `${eok.toLocaleString()}억${man ? ` ${man.toLocaleString()}만` : ''}` : man ? `${man.toLocaleString()}만` : n.toLocaleString(); };
const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const day = s => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
const add = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
const md = d => `${d.getMonth() + 1}월 ${d.getDate()}일`;
const diff = (a, b) => Math.round((a - b) / 864e5);
function when(ts) {
  const d = new Date(ts * 1000), n = diff(add(new Date(), 0), add(d, 0)), h = d.getHours();
  const t = `${h < 12 ? '오전' : '오후'} ${h % 12 || 12}:${String(d.getMinutes()).padStart(2, '0')}`;
  return n === 0 ? t : n === 1 ? `어제 ${t}` : md(d);
}
const head = (a, b = '') => `<div class="head"><h2>${a}</h2>${b}</div>`;
const kv = (a, b, c = '') => `<div class="kv"><div>${a}</div><div class="n">${b}</div><div class="n">${c}</div></div>`;
const sw = (on, attr) => `<button class="sw" role="switch" aria-checked="${!!on}" ${attr}></button>`;
const icon = n => `<img src="img/i_${n}.png" alt="">`;

// ---- 기록: 오늘까지 합친 날짜별 [경험치 %, 사냥 초, 조각, 레벨업 수]
function records() {
  const t = S.today, h = {...S.history};
  h[t.date] = [t.gained_pct, t.seconds, t.frag, t.levels];
  return h;
}
const played = r => r && (r[0] || r[1] || r[2]);

// ---- 그리기
const draw = {
  app() {
    const a = S.app, find = a.running && a.state === 'search';
    document.body.classList.toggle('maxed', a.max);
    document.body.classList.toggle('runeon', a.state === 'rune');
    $('#source .dot').className = 'dot ' + (!a.running ? '' : a.state === 'rune' ? 'rune' : find ? 'find' : 'on');
    $('#source span').textContent = a.waiting ? '메이플스토리를 켜면 바로 시작해요' : !a.running ? `${a.source} 감시 쉬는 중` : find ? `${a.source}에서 미니맵 찾는 중` : `${a.source} 감시 중`;
    $('#toggle').textContent = a.running ? '잠깐 쉬기' : '다시 감시하기';
    $('#pip').setAttribute('aria-checked', a.pip);
    $('#vol .name').textContent = a.sound;
    if (!volDrag) setVolume(a.volume);
    const u = a.update;
    $('#update').hidden = !u;
    if (u) {
      $('#update').textContent = `새 버전 ${u.version}`;
      if (u.popup && !draw.told) { draw.told = true; if (!dlg.open) { openUpdate(); send('update', {value: 'seen'}); } }
    }
    if (dlg.open && dlg.dataset.kind === 'update') u ? openUpdate() : dlg.close();
    else if (dlg.open && dlg.dataset.kind === 'settings') u && u.busy ? openUpdate() : openSettings();   // 업데이트 버튼의 결과
  },
  map() {
    const m = S.map, a = S.app;
    if (!m.img) {
      const t = m.note || (!a.running ? '감시를 쉬고 있어요' : a.waiting ? '게임을 켜면 미니맵이 여기 보여요' : '게임 왼쪽 위 미니맵을 열어 주세요');
      put('#map', `<p>${esc(t)}</p>`);
      return;
    }
    const k = Math.min(336 / m.w, 130 / m.h), dots = m.runes.map(([x, y]) => `<i class="halo" style="left:${x * 100}%;top:${y * 100}%"></i>`).join('');
    let box = $('#map .box');
    if (!box) { put('#map', ''); $('#map')._h = null; $('#map').innerHTML = '<div class="box"><img alt="미니맵"><span></span></div>'; box = $('#map .box'); }
    box.style.cssText = `width:${m.w * k}px;height:${m.h * k}px`;
    if (box.firstChild.src !== m.img) box.firstChild.src = m.img;
    if (box.lastChild.innerHTML !== dots) box.lastChild.innerHTML = dots;
  },
  rune() {
    const r = S.rune, a = S.app, off = S.rows[0] && !S.rows[0].on;
    const last = r.used ? `마지막 룬 ${when(r.used)}` : '첫 룬을 기다려요';
    let big = '룬 기다리는 중', sub = last;
    if (r.on) { big = '룬 떴어요'; sub = [r.place && `지도 ${r.place}`, r.ago < 60 ? `${r.ago}초 전` : `${Math.floor(r.ago / 60)}분 전`].filter(Boolean).join(' · '); }
    else if (!a.running) big = '감시 쉬는 중';
    else if (off) big = '룬 알림 꺼짐';
    else if (a.state === 'search') { big = '미니맵 찾는 중'; }
    else if (r.left) { big = `다음 룬까지 ${clock(r.left)}`; }
    $('#rune').classList.toggle('on', r.on);
    put('#rune', `${icon('rune')}<div><div class="big n">${big}</div><div class="sub n">${sub}</div></div>`);
    const n = r.bless, c = r.chance, known = c !== null;
    const txt = !known ? '모름' : c === 0 ? `${4 - n}번 뒤` : c === 100 ? '확정' : `${c}%`;
    const why = !known ? '축복의 룬을 먹으면 저절로 세요' : c === 0 ? '축복의 룬이 나오기 시작해요' : c === 100 ? '다음 룬은 꼭 축복이에요' : '다음 룬이 축복일 확률';
    put('#bless', head('축복의 룬', `<button class="link" id="blessEdit">${known ? `일반 룬 ${n}번 씀` : '직접 맞추기'}</button>`) +
      `<div class="line"><div class="pc n">${txt}</div><div style="flex:1"><div class="pips">${[0, 1, 2, 3, 4, 5, 6].map(i => `<i class="${known && i < n ? 'on' : ''}"></i>`).join('')}</div><div class="sub">${why}</div></div></div>`);
  },
  character() {
    const c = S.character;
    if (!c.name || (!c.connected && !c.level)) {
      put('#char', head('내 캐릭터') + `<div class="empty"><b>캐릭터를 연결해 보세요</b><p>레벨과 전투력이 어떻게 자라는지,<br>다른 캐릭터까지 여기서 볼 수 있어요.<br>넥슨 오픈 API 키로 연결해요 (무료).</p><button class="btn go" data-do="character">연결하기</button></div>`);
      $('#others').hidden = true;
      return;
    }
    const from = !c.power ? '' : c.power === c.power_now ? '지금이 가장 높아요' : `${md(day(c.power_day))} · 지금 ${c.power_now}`;
    put('#char', head(`<button data-do="character" title="성장 기록 보기">${esc(c.name)}</button>`, `<span class="sub">${esc([c.world, c.job].filter(Boolean).join(' · '))}</span>`) +
      `<button class="stage" data-do="character" aria-label="성장 기록 보기">${c.img ? `<img src="${c.img}" alt="">` : ''}</button>` +
      `<div class="two">${kv('레벨', c.level ?? '–', c.guild ? `길드 ${esc(c.guild)}` : '')}${kv('최고 전투력', c.power || '–', from)}</div>`);
    const o = c.others || [];
    $('#others').hidden = !o.length;
    put('#others', head('다른 캐릭터') + `<div class="four">${o.map(x => `<button data-do="character" title="${esc(x.name)}">${x.img ? `<img src="${x.img}" alt="${esc(x.name)}">` : '<div class="ph"></div>'}<span class="n">${x.level}</span></button>`).join('')}</div>`);
    draw.level();
  },
  rows() {
    const row = r => {
      const live = r.active && r.status !== 'idle' && r.on;
      let t = '안 쓰는 중', num = false, bar = '', cls = '';
      const w = s => Math.max(.8, Math.min(100, s / 9));
      if (!r.on) t = '꺼짐';
      else if (r.key === 'rune') {
        if (r.status === 'rune') { t = '떴어요'; cls = 'hot glow'; }
        else if (r.status === 'search') t = '미니맵 찾는 중';
        else if (r.secs > 0) { t = clock(r.secs); num = true; bar = `<i class="cool" style="width:${w(r.secs)}%"></i>`; }
        else t = r.status === 'idle' ? '쉬는 중' : '기다리는 중';
      } else if (r.key === 'exp') {
        t = {ok: '사냥 중', stopped: '멈췄어요', idle: '쉬는 중'}[r.status] || '확인 중';
        if (r.status === 'stopped') cls = 'hot glow';
      } else if (r.status === 'idle') t = '쉬는 중';
      else if (live && r.secs === null) { t = '10분 이상'; bar = '<i class="long" style="width:100%"></i>'; }
      else if (live) { t = clock(r.secs); num = true; cls = r.secs <= Math.max(60, r.before) ? 'hot' : ''; if (r.status === 'alert') cls += ' glow'; bar = `<i style="width:${w(r.secs)}%"></i>`; }
      const bf = r.key === 'rune' ? '뜨면 바로' : r.key === 'exp' ? `${r.before}초 멈추면` : `${span(r.before)} 전`;
      const pic = r.icon ? icon(r.icon) : '<span class="xp">EXP</span>';
      return `<div class="al ${r.on ? '' : 'off'} ${cls}"><div class="nm">${pic}${r.name}</div><div class="ax">${bar}</div><div class="tm n ${num ? 'num' : ''}">${t}</div><div class="wh"><button data-edit="${r.key}">${bf}</button></div><div class="rp"><button data-edit="${r.key}">${r.repeat ? `${r.repeat}초마다` : '한 번'}</button></div>${sw(r.on, `data-row="${r.key}" aria-label="${r.name} 알림"`)}</div>`;
    };
    put('#alerts', `<div class="al hd"><div class="nm"></div><div class="ax n"><span style="left:0">지금</span><span style="left:33.3%;transform:translateX(-50%)">5분</span><span style="left:66.6%;transform:translateX(-50%)">10분</span><span style="right:0">15분</span></div><div class="tm">남은 시간</div><div class="wh">알림</div><div class="rp">반복</div><div style="width:38px"></div></div>` + S.rows.map(row).join(''));
    if (draw.runeOn !== S.rows[0].on) { draw.runeOn = S.rows[0].on; draw.rune(); }
  },
  today() {
    const t = S.today, d = day(t.date), other = t.gained_pct - t.hunt_pct, big = `+${t.gained_pct.toFixed(2)}%`;
    const st = {ok: '사냥 중', stopped: '경험치가 멈췄어요', wait: '사냥하는지 보는 중', search: '경험치바 찾는 중'}[S.app.exp] || '쉬는 중';
    const alt = t.seconds - t.main_seconds >= 60 ? `본캐 ${hours(t.main_seconds)}` : st;
    put('#today', head('오늘', `<span class="sub n">${md(d)} ${WD[d.getDay()]}요일</span>`) +
      `<div class="foil n ${big.length > 7 ? 'mid' : ''}">${big}</div><div class="exp n">${t.gained_exp ? `경험치 ${korean(t.gained_exp)}` : '오늘 얻은 경험치'}${t.levels ? ` · 레벨 업 ${t.levels}번` : ''}</div><div class="grid">` +
      kv('사냥 시간', hours(t.seconds), alt) +
      kv('시간당', t.rate_today == null ? '–' : `+${t.rate_today.toFixed(3)}%`, t.rate_week ? `최근 7일 +${t.rate_week.toFixed(3)}%` : '10분 사냥하면 나와요') +
      kv('솔 에르다 조각', `${t.frag}개`, t.frag_last == null ? '조각 창을 열면 세요' : `가진 조각 ${t.frag_last}개`) +
      kv('사냥 외', `+${Math.max(0, other).toFixed(2)}%`, '퀘스트 · 보상') + '</div>');
    $('#exp').className = t.pct == null ? 'none' : t.pct < 56 ? 'low' : '';
    // 진한 칸 = 오늘 0시에 있던 만큼, 연한 칸 = 오늘 올린 만큼 (오늘 레벨 업을 했으면 지금 레벨은 모두 오늘 것)
    const from = t.pct == null ? 0 : t.levels ? 0 : Math.max(0, t.pct - t.gained_pct);
    $('#exp i').style.width = `${from}%`;
    $('#exp b').style.left = `${from}%`;
    $('#exp b').style.width = `${(t.pct || 0) - from}%`;
    $('#exp div').textContent = t.pct == null ? '게임 화면의 경험치바를 읽으면 여기에 보여요' : `${t.exp.toLocaleString()}  [${t.pct.toFixed(3)}%]${t.gained_pct > 0 ? `  ·  오늘 +${t.gained_pct.toFixed(3)}%` : ''}`;
    draw.level(); draw.week();
  },
  week() {
    const h = records(), now = day(S.today.date), rows = [...Array(7)].map((_, i) => { const d = add(now, -i); return [d, h[iso(d)]]; });
    const top = Math.max(1, ...rows.map(([, r]) => r ? r[1] : 0)), sum = [0, 0, 0];
    const body = rows.map(([d, r], i) => {
      const on = played(r);
      if (on) { sum[0] += r[0]; sum[1] += r[1]; sum[2] += r[2]; }
      return `<div class="tr n ${i ? '' : 'now'} ${on ? '' : 'zero'}"><span>${i ? `${d.getDate()}일 ${WD[d.getDay()]}` : '오늘'}</span><span class="bar">${on && r[1] ? `<i style="width:${Math.max(4, r[1] / top * 100)}%"></i>` : ''}</span><span class="t">${on ? hm(r[1]) : '–'}</span><span class="p">${on ? `+${r[0].toFixed(2)}%` : '–'}</span><span class="f">${on ? r[2] : '–'}</span></div>`;
    }).join('');
    const tail = (a, k, c) => `<div class="tr n ${c}"><span>${a}</span><span class="t">${hm(sum[1] / k)}</span><span class="p">+${(sum[0] / k).toFixed(2)}%</span><span class="f">${Math.round(sum[2] / k)}</span></div>`;
    put('#week', head('최근 7일', '<button class="link" id="calendar">달력으로 보기</button>') + `<div style="margin-top:9px">${body}</div>${tail('합계', 1, 'sum')}${tail('하루 평균', 7, 'avg')}`);
    const all = Object.entries(h).filter(([, r]) => played(r) && r[0] <= 300);
    const best = (name, i, f) => { const b = all.reduce((m, x) => !m || x[1][i] > m[1][i] ? x : m, null); return `<div class="r n"><span>${name}</span><b>${b && b[1][i] ? f(b[1][i]) : '–'}</b><span class="sub">${b && b[1][i] ? md(day(b[0])) : ''}</span></div>`; };
    put('#best', head('최고 기록', '<span class="sub">하루에</span>') + `<div style="margin-top:5px">${best('경험치', 0, v => `+${v.toFixed(2)}%`)}${best('사냥 시간', 1, hm)}${best('조각', 2, v => `${v}개`)}</div>`);
  },
  history() { if (S.today) { draw.level(); draw.week(); } },
  level() { if (S.today && S.history && S.character) level(); },
  sunday() {
    const u = S.sunday, el = $('#sunday'), now = u.on && u.days === 0;
    el.className = `chip ${now ? 'today' : ''} ${u.on && u.fresh ? 'fresh' : ''}`;
    el.querySelector('b').textContent = now ? `오늘 썬데이${u.lines.length ? ` · ${u.lines[0]}` : ' 메이플!'}` : u.on && u.lines.length ? `썬데이 · ${u.lines[0]}` : '썬데이 메이플';
    el.querySelector('span').textContent = (u.on && u.lines.length > 1 ? `외 ${u.lines.length - 1}개  ` : '') + (!u.on || now ? '' : u.days === 1 ? '내일' : `${u.days}일 뒤`);
    el.title = u.on ? [u.title, ...u.lines].join('\n') : '썬데이 메이플';
    if (dlg.open && dlg.dataset.kind === 'sunday') openSunday();
  },
  settings() { if (dlg.open && dlg.dataset.kind === 'settings') openSettings(); if (popKey) openRow(popKey); },
};

// ---- 레벨 그래프: 경험치 선 + 사냥 시간 + 조각이 같은 날짜 축을 쓴다
function level() {
  const t = S.today, h = records(), now = day(t.date), lv = S.character.main_level;
  const next = lv ? `Lv.${lv + 1}` : '다음 레벨';
  let left = null, days = null;
  if (t.pct != null && t.rate_week) { left = (100 - t.pct) / t.rate_week; if (t.per_day) days = Math.max(1, Math.ceil((100 - t.pct) / t.per_day)); }
  const leftText = left == null ? '' : left < 1 ? `${Math.max(1, Math.round(left * 60))}분` : `${Math.round(left)}시간`;
  const keys = Object.keys(h).filter(k => played(h[k]) && diff(now, day(k)) >= 0).sort();
  const some = keys.length > 1 || played(h[t.date]);
  let html = head('레벨 업', left == null ? (some ? '<div class="n">30분쯤 사냥하면 레벨 업 날짜를 알려줘요</div>' : '') :
    `<div class="n"><span>남은 사냥 <b>${leftText}</b></span>${days ? `<span>지금처럼 하면 <b class="go">${days}일 뒤</b></span>` : ''}</div>`) + '<div id="chart"></div>';
  put('#level', html);
  const box = $('#chart'), W = box.clientWidth, H = box.clientHeight;
  if (!W || !H) return;
  if (!some) { put('#chart', `<div class="none"><b>사냥을 시작하면 그래프가 그려져요</b><p>게임을 켜고 평소처럼 사냥하세요. 경험치와 사냥 시간, 솔 에르다 조각을 저절로 읽어서 날마다 쌓아요. 30분쯤 지나면 레벨 업 날짜도 알려줘요.</p></div>`); return; }
  const past = Math.max(7, Math.min(30, diff(now, day(keys[0])) + 1)), ahead = days ? Math.min(days, 30) : 8, N = past + ahead;
  const step = W / N, X = i => (i + .5) * step, d0 = add(now, 1 - past), list = [...Array(past)].map((_, i) => { const d = add(d0, i); return {d, r: h[iso(d)] || [0, 0, 0, 0]}; });
  const fr = H - 4, b1 = H * .77, top = 34, bot = H * .5, hBar = H * .21, hFrag = H * .125;
  // 지금 %에서 거꾸로 빼며 날마다의 % (이 레벨 안에서만)
  const pts = []; let p = t.pct;
  if (p != null) for (let i = past - 1; i >= 0 && p >= 0 && list[i].r[0] <= 300; i--) { pts.unshift([i, p]); if (list[i].r[3]) break; p -= list[i].r[0]; }
  const lo = pts.length ? Math.max(0, Math.floor(pts[0][1]) - 3) : 0, Y = v => bot - (v - lo) / (100 - lo) * (bot - top);
  const mh = Math.max(1, ...list.map(x => x.r[1])), mf = Math.max(1, ...list.map(x => x.r[2]));
  const nx = X(past - 1), ny = t.pct == null ? 0 : Y(t.pct), rest = W - nx;
  let g = '';
  list.forEach(({d, r}, i) => {
    const last = i === past - 1, w = Math.min(step * .72, 30), x = X(i) - w / 2;
    if (r[1]) { const v = Math.max(2, r[1] / mh * hBar); g += `<rect x="${x}" y="${b1 - v}" width="${w}" height="${v}" rx="2" fill="${last ? '#fff' : '#4B70C8'}"/>`; }
    if (r[2]) { const v = Math.max(2, r[2] / mf * hFrag); g += `<rect x="${x}" y="${fr - v}" width="${w}" height="${v}" rx="2" fill="${last ? '#fff' : '#9A80F0'}"/>`; }
    if (step > 17.5 || (past - 1 - i) % 2 === 0) g += `<text x="${X(i)}" y="${b1 + 19}" text-anchor="middle" font-size="11.5" font-weight="${last ? 750 : 550}" fill="${last ? '#fff' : '#98A1B8'}">${d.getDate()}</text>`;
  });
  const line = pts.map(([i, v]) => `${X(i)},${Y(v)}`).join(' ');
  if (t.pct != null) {
    g += `<line x1="0" x2="${W}" y1="${top}" y2="${top}" stroke="#fff" stroke-opacity=".2"/><text x="0" y="${top - 10}" font-size="13" font-weight="650" fill="#C6CBDA">${next}</text>`;
    if (pts.length > 1) g += `<polygon points="${X(pts[0][0])},${bot} ${line} ${nx},${bot}" fill="url(#g)"/><polyline points="${line}" fill="none" stroke="url(#l)" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>`;
    if (days) {
      const ex = X(past - 1 + ahead), ey = Y(t.pct + (100 - t.pct) * ahead / days), end = add(now, days);
      g += `<line x1="${nx}" y1="${ny}" x2="${ex}" y2="${ey}" stroke="#FFCE38" stroke-width="2.5" stroke-dasharray="1 7" stroke-linecap="round"/>`;
      if (ahead === days) g += `<circle cx="${ex}" cy="${ey}" r="7" fill="#FFCE38" stroke="#12141C" stroke-width="3"/>`;
      g += `<text x="${W}" y="${top - 12}" text-anchor="end" font-size="15" font-weight="750" fill="#FFCE38">${end.getFullYear() !== now.getFullYear() ? `${end.getFullYear()}년 ` : ''}${md(end)}</text>`;
    }
    const tight = ny - 13 < top + 16, lx = nx > 90 ? nx - 10 : nx + 12;
    g += `<circle cx="${nx}" cy="${ny}" r="6" fill="#fff" stroke="#12141C" stroke-width="3"/><text x="${lx}" y="${tight ? ny + 26 : ny - 13}" text-anchor="${nx > 90 ? 'end' : 'start'}" font-size="17" font-weight="750" fill="#fff" stroke="#12141C" stroke-width="5" paint-order="stroke">${t.pct.toFixed(2)}%</text>`;
  }
  else g += `<text x="0" y="${(top + bot) / 2}" font-size="14" fill="#A4ABBE">게임 화면에서 경험치를 읽으면 그래프가 이어져요</text>`;
  const lg = (y, c, a, b) => rest < 150 ? '' : `<g transform="translate(${nx + 34},${y})"><rect width="12" height="12" y="-10" rx="2" fill="${c}"/><text x="20" font-size="13.5" font-weight="600" fill="#C6CBDA">${a}</text><text x="20" y="21" font-size="15" font-weight="720" fill="#fff">${b}</text></g>`;
  const tot = i => list.reduce((s, x) => s + x.r[i], 0);
  g += `<line x1="0" x2="${W}" y1="${b1 + .5}" y2="${b1 + .5}" stroke="#fff" stroke-opacity=".12"/><line x1="0" x2="${W}" y1="${fr + .5}" y2="${fr + .5}" stroke="#fff" stroke-opacity=".12"/>` +
    lg(b1 - 34, '#4B70C8', '하루 사냥 시간', `모두 ${hours(tot(1)).replace(/(\d+시간) .*/, '$1')}`) + lg(fr - 30, '#9A80F0', '솔 에르다 조각', `모두 ${tot(2).toLocaleString()}개`);
  put('#chart', `<svg width="${W}" height="${H}" class="n" role="img" aria-label="날짜별 경험치, 사냥 시간, 조각"><defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#6FC9FF" stop-opacity=".42"/><stop offset="1" stop-color="#6FC9FF" stop-opacity="0"/></linearGradient><linearGradient id="l" gradientUnits="userSpaceOnUse" x1="0" x2="${nx}"><stop stop-color="#3C8DFF"/><stop offset="1" stop-color="#B9F3FF"/></linearGradient></defs>${g}</svg>`);
  level.at = {step, past, list};
}
document.addEventListener('mousemove', e => {           // 그래프 위에서 그날 기록 보기
  const box = $('#chart'), at = level.at, old = $('.tip');
  const c = at && box && e.target.closest && e.target.closest('#chart') && box.querySelector('svg') && box.getBoundingClientRect();
  const i = c ? Math.floor((e.clientX - c.left) / c.width * box.clientWidth / at.step) : -1;
  if (!c || i < 0 || i >= at.past) { old && old.remove(); return; }
  const {d, r} = at.list[i], tip = old || box.appendChild(Object.assign(document.createElement('div'), {className: 'tip n'}));
  tip.innerHTML = `<b>${md(d)} ${WD[d.getDay()]}요일</b><br>` + (played(r) ? `경험치 +${r[0].toFixed(2)}%<br>사냥 ${hours(r[1])}<br>조각 ${r[2]}개` : '기록 없음');
  const x = (i + .5) * at.step;
  tip.style.left = `${x > box.clientWidth - 190 ? x - tip.offsetWidth - 14 : x + 14}px`;
  tip.style.top = `${box.clientHeight * .28}px`;
});

// ---- 소리 크기
let volDrag = false;
const vol = $('#vol input');
function setVolume(v) { vol.value = v; vol.style.setProperty('--v', `${v}%`); $('#vol output').textContent = `${v}%`; $('#vol').classList.toggle('off', v === 0); }
vol.addEventListener('input', () => { volDrag = true; setVolume(+vol.value); send('volume', {value: +vol.value}); });
vol.addEventListener('change', () => { volDrag = false; S.app.volume = +vol.value; send('volume', {value: +vol.value, done: true}); });

// ---- 알림 한 줄의 설정
let popKey = null, popAt = null;
const seg = (items, now, attr) => `<div class="seg">${items.map(([v, n]) => `<button aria-pressed="${v === now}" ${attr}="${v}">${n}</button>`).join('')}</div>`;
function openRow(key, from) {
  const r = S.rows.find(x => x.key === key), s = S.settings;
  if (!r || !s) return;
  let html = '';
  if (key === 'exp') html += '<h3>경험치가 이만큼 안 오르면 알림 (마을에선 안 울려요)</h3>' + seg(s.idle.map(v => [v, `${v}초`]), r.before, 'data-before');
  else if (key !== 'rune') html += '<h3>끝나기 얼마 전에 알릴까요?</h3>' + seg(s.before.map(v => [v, span(v)]), r.before, 'data-before');
  if (key !== 'exp') {
    html += `<h3>${key === 'rune' ? '룬이 계속 있으면 다시 알림' : '끝날 때까지 다시 알림'}</h3>` + seg(s.repeat[key === 'rune' ? 'rune' : 'buff'].map(v => [v, v ? `${v}초마다` : '한 번']), r.repeat, 'data-repeat');
    html += `<h3>소리</h3><div class="pick"><select aria-label="알림 소리">${s.sounds[key].map(([v, n]) => `<option value="${esc(v)}" ${v === r.sound ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select><button class="btn" data-play>듣기</button></div>`;
  } else html += '<div class="pick" style="margin-top:14px"><button class="btn" data-play>소리 듣기</button></div>';
  popKey = key;
  const pop = put('#pop', html);
  pop.hidden = false;
  if (from) popAt = from;
  const z = zoom, b = popAt.getBoundingClientRect ? $(`[data-edit="${key}"]`).getBoundingClientRect() : popAt, W = innerWidth / z, H = innerHeight / z;
  const y = b.bottom / z + 8;
  pop.style.left = `${Math.min(W - 364, Math.max(12, b.left / z - 130))}px`;
  pop.style.top = `${Math.min(H - pop.offsetHeight - 12, y)}px`;
}
function closePop() { if (popKey) { const b = $(`[data-edit="${popKey}"]`); popKey = null; $('#pop').hidden = true; b && b.focus({preventScroll: true, focusVisible: false}); } }

// ---- 가운데 뜨는 창
const dlg = $('#dlg'), X = '<button class="x" data-close aria-label="닫기"><svg viewBox="0 0 12 12"><path d="M1 1l10 10M11 1L1 11"/></svg></button>';
function show(kind, title, html) {
  dlg.dataset.kind = kind;
  put('#dlg', `<div class="dh"><span>${title}</span>${X}</div><div class="db">${html}</div>`);
  if (!dlg.open) { closePop(); dlg.showModal(); }
}
function openSettings() {
  if (!S.settings) return;
  const s = S.settings, a = S.app;
  const opt = (k, b, d) => `<div class="opt"><div><b>${b}</b><small>${d}</small></div>${sw(s[k], `data-set="${k}" aria-label="${b}"`)}</div>`;
  const pick = (k, b, list) => `<div class="opt"><div><b>${b}</b></div><div class="seg">${list.map(([v, n]) => `<button aria-pressed="${v === s[k]}" data-set="${k}" data-v="${v}">${n}</button>`).join('')}</div></div>`;
  show('settings', '설정', `<div class="cols"><div><h3>시작</h3>${opt('startup', 'Windows와 같이 켜기', '창 없이 트레이에서 조용히 켜져요')}${opt('auto_start', '켜면 바로 감시하기', '버튼을 누르지 않아도 시작해요')}
    <h3>감시</h3><div class="opt"><div><b>감시할 화면</b><small>${esc(a.source)}</small></div><button class="btn" data-open="source">바꾸기</button></div>
    <div class="opt"><div><b>미니맵 위치</b><small>${s.manual ? '직접 지정한 자리를 봐요' : '저절로 찾아요'}</small></div><button class="btn" data-region="${s.manual ? 'auto' : 'pick'}">${s.manual ? '저절로 찾기' : '직접 지정'}</button></div></div>
    <div><h3>작은 창</h3>${opt('pip', '게임 위에 작은 창 띄우기', '룬과 버프 남은 시간이 보여요')}${opt('pip_frag', '작은 창에 오늘 기록 보이기', '오늘 얻은 경험치와 솔 에르다 조각')}
    ${pick('pip_size', '크기', [['small', '작게'], ['normal', '보통'], ['large', '크게'], ['xlarge', '더 크게']])}${pick('pip_alpha', '투명도', [['solid', '없음'], ['normal', '조금'], ['light', '옅게'], ['lighter', '더 옅게']])}
    <h3>기록</h3><div class="opt"><div><b>오늘 기록 지우기</b><small>경험치, 사냥 시간, 조각이 0부터 시작해요</small></div><button class="btn" data-open="reset">지우기</button></div></div></div>
    <div class="foot"><span class="sub">룬 알리미 ${esc(a.version)}${a.check ? ` · ${esc(a.check)}` : ''}</span><button class="btn" data-update="check">업데이트</button></div>`);
}
let sources = null;
function openSource() {
  if (!S.settings) return;
  const s = S.settings, list = sources || [];
  show('source', '감시할 화면', `<div class="list" style="margin-top:12px">${list.map((x, i) => `<button data-src="${i}" aria-pressed="${x.now}"><span>${esc(x.name)}</span><small>${esc(x.sub)}</small></button>`).join('') || '<button disabled>찾는 중</button>'}</div>
    <div class="opt" style="margin-top:10px"><div><b>화면 받는 방식</b><small>미니맵이 검게 나오면 호환으로 바꿔 보세요</small></div><div class="seg" style="width:150px"><button data-mode="wgc" aria-pressed="${s.mode !== 'screen'}">기본</button><button data-mode="screen" aria-pressed="${s.mode === 'screen'}">호환</button></div></div>
    <div class="opt"><div><b>다음에도 이 화면 감시하기</b><small>끄면 켤 때마다 메이플스토리를 찾아요</small></div>${sw(s.remember, 'data-remember aria-label="다음에도 이 화면 감시하기"')}</div>`);
}
function openReset() {
  show('reset', '오늘 기록을 지울까요?', `<p class="sub" style="width:380px;line-height:1.6;margin-top:6px">오늘 얻은 경험치, 사냥 시간, 조각을 모두 지워요. 되돌릴 수 없어요. 지난 날짜 기록은 그대로예요.</p><div class="foot"><button class="btn" data-close autofocus>그대로 두기</button><button class="btn red" data-reset>지우기</button></div>`);
}
function openBless() {
  if (!S.rune) return;
  const n = S.rune.bless;
  show('bless', '축복의 룬 맞추기', `<p class="sub" style="width:430px;line-height:1.6;margin:6px 0 14px">마지막으로 축복의 룬을 먹은 뒤 일반 룬을 몇 번 풀었나요? 모르면 그대로 두세요. 다음 축복의 룬부터 저절로 세요.</p>${seg([0, 1, 2, 3, 4, 5, 6, 7].map(v => [v, `${v}번`]), n, 'data-bless')}
    <div class="opt" style="margin-top:16px"><div><b>방금 룬을 풀었나요?</b><small>앱이 놓쳤을 때 15분을 다시 세요</small></div><button class="btn" data-used>방금 풀었어요</button></div>`);
}
function openUpdate() {
  const u = S.app.update;
  if (!u) return;
  show('update', `새 버전 ${esc(u.version)}이 나왔어요`, `<div class="notes">${esc(u.notes.replace(/[*\`]/g, '').trim() || '바뀐 내용이 적혀 있지 않아요.')}</div><p class="sub" style="width:520px;margin-top:12px">${esc(u.msg || '잠깐 꺼졌다가 새 버전으로 다시 켜져요. 기록과 설정은 그대로예요.')}</p>
    <div class="foot"><button class="btn" data-update="skip" ${u.busy ? 'disabled' : ''} style="margin-right:auto">이 버전 건너뛰기</button><button class="btn" data-close>나중에</button><button class="btn go" data-update="go" ${u.busy ? 'disabled' : ''}>업데이트</button></div>`);
}
function openSunday() {
  const u = S.sunday;
  if (!u) return;
  const page = '<button class="btn" data-sunday="page">공식 페이지에서 보기</button>';
  if (!u.on) {
    show('sunday', '썬데이 메이플', `<div class="sun" style="width:440px"><p>${u.key ? '이번 썬데이 메이플이 아직 안 올라왔어요. 올라오면 여기에 저절로 보여요.' : '넥슨 오픈 API 키를 연결하면 이번 썬데이 혜택이 여기에 저절로 보여요 (무료).'}</p></div>
      <div class="foot">${page}${u.key ? '' : '<button class="btn go" data-do="character" data-shut>연결하기</button>'}</div>`);
    return;
  }
  const d = day(u.start), when = `${md(d)} ${WD[d.getDay()]}요일`;
  show('sunday', esc(u.title), `<div class="sun"><div class="when">${when} · <b>${u.days === 0 ? '오늘이에요!' : u.days === 1 ? '내일이에요' : `${u.days}일 뒤`}</b>${u.lines.length ? ` · ${esc(u.lines.join(', '))}` : ''}</div>
    ${u.images.length ? `<div class="pic" tabindex="0">${u.images.map(x => `<img src="${esc(x)}" alt="${esc([u.title, ...u.lines].join(', '))}">`).join('')}</div>` : '<p>안내 그림을 받지 못했어요. 공식 페이지에서 볼 수 있어요.</p>'}</div>
    <div class="foot"><span class="sub">Data based on NEXON Open API</span>${page}</div>`);
}
let month = null;
function openCalendar(move = 0) {
  if (!S.today) return;
  const now = day(S.today.date), h = records();
  if (!month || !dlg.open) month = new Date(now.getFullYear(), now.getMonth(), 1);
  month = new Date(month.getFullYear(), month.getMonth() + move, 1);
  const first = add(month, -((month.getDay() + 6) % 7)), n = Math.ceil((diff(month, first) + new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate()) / 7) * 7, sum = [0, 0, 0];
  const cells = [...Array(n)].map((_, i) => {
    const d = add(first, i), r = h[iso(d)];
    if (d.getMonth() !== month.getMonth()) return '<div class="d none"></div>';
    if (!played(r)) return `<div class="d no n ${diff(d, now) === 0 ? 'now' : ''}">${d.getDate()}</div>`;
    sum.forEach((_, k) => { sum[k] += r[k]; });
    return `<div class="d n ${diff(d, now) === 0 ? 'now' : ''}">${d.getDate()}<br><b>+${r[0].toFixed(2)}%</b><br>${hours(r[1])}<br>${r[2] ? `<em>조각 ${r[2]}</em>` : ''}</div>`;
  }).join('');
  show('calendar', '사냥 달력', `<div class="nav"><button class="btn" data-month="-1" aria-label="지난달">‹</button><b class="n">${month.getFullYear()}년 ${month.getMonth() + 1}월</b><button class="btn" data-month="1" aria-label="다음 달">›</button><span class="sub n">경험치 +${sum[0].toFixed(2)}% · 사냥 ${hours(sum[1])} · 조각 ${sum[2].toLocaleString()}개</span></div><div class="cal">${[...'월화수목금토일'].map(x => `<span>${x}</span>`).join('')}${cells}</div>`);
}

// ---- 누르기
const open = {source() { sources = null; send('sources'); openSource(); }, reset: openReset};
document.addEventListener('click', e => {
  const b = e.target.closest('button'), d = b ? b.dataset : {};
  if (popKey && !e.target.closest('#pop') && !('edit' in d)) closePop();
  if (e.target === dlg) { const r = dlg.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dlg.close(); return; }
  if (!b) return;
  const row = popKey, on = b.getAttribute('aria-checked') !== 'true', act = {min: 'minimize', max: 'maximize', close: 'close', toggle: 'toggle', pip: 'pip'}[b.id];
  if (act) send(act);
  else if (b.id === 'source') open.source();
  else if (b.id === 'settings') openSettings();
  else if (b.id === 'update') openUpdate();
  else if (b.id === 'calendar') openCalendar();
  else if (b.id === 'sunday') { openSunday(); send('sunday'); }
  else if (d.sunday) send('sunday', {value: d.sunday});
  else if (b.id === 'blessEdit') openBless();
  else if ('close' in d) dlg.close();
  else if (d.do) { if ('shut' in d) dlg.close(); send(d.do); }
  else if (d.edit) d.edit === popKey ? closePop() : openRow(d.edit, b);
  else if (d.row) send('row', {key: d.row, what: 'on', value: on});
  else if (d.before) send('row', {key: row, what: 'before', value: +d.before});
  else if (d.repeat) send('row', {key: row, what: 'repeat', value: +d.repeat});
  else if ('play' in d) send('play', {key: row});
  else if (d.set) send('setting', {key: d.set, value: d.v || on});
  else if (d.open) open[d.open]();
  else if (d.region) { dlg.close(); send('region', {value: d.region}); }
  else if (d.src) { send('source', {index: +d.src, mode: S.settings.mode, remember: S.settings.remember}); dlg.close(); }
  else if (d.mode) send('source', {index: null, mode: d.mode, remember: S.settings.remember});
  else if ('remember' in d) send('source', {index: null, mode: S.settings.mode, remember: on});
  else if ('reset' in d) { send('reset'); dlg.close(); }
  else if (d.bless) { send('bless', {value: +d.bless}); dlg.close(); }
  else if ('used' in d) { send('rune_used'); dlg.close(); }
  else if (d.update) { send('update', {value: d.update}); if (d.update === 'skip') dlg.close(); }
  else if (d.month) openCalendar(+d.month);
});
$('#pop').addEventListener('change', e => { if (e.target.tagName === 'SELECT') send('row', {key: popKey, what: 'sound', value: e.target.value}); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closePop(); });
document.querySelectorAll('.edge').forEach(x => x.addEventListener('mousedown', e => { if (e.button === 0) { e.preventDefault(); send('resize', {edge: x.dataset.e}); } }));
document.addEventListener('dragstart', e => e.preventDefault());

// ---- 크기: 1500×900 으로 그리고, 창이 작으면 통째로 줄인다 (크면 칸이 넓어진다)
let zoom = 1;
function fit() {
  zoom = Math.min(1.6, Math.max(.5, Math.min(innerWidth / 1500, innerHeight / 900)));
  for (const q of ['#app', '#pop', '#dlg']) $(q).style.zoom = zoom;
  $('#app').style.width = `${innerWidth / zoom}px`;
  $('#app').style.height = `${innerHeight / zoom}px`;
  closePop();
  draw.level();
}
addEventListener('resize', fit);

// ---- 받기
function receive(m) {
  Object.assign(S, m);
  if (m.toast) { const t = $('#toast'); t.textContent = m.toast; t.classList.add('on'); clearTimeout(receive.t); receive.t = setTimeout(() => t.classList.remove('on'), 2200); }
  if (m.sources) { sources = m.sources; if (dlg.open && dlg.dataset.kind === 'source') openSource(); }
  for (const k of ['app', 'map', 'rows', 'rune', 'character', 'today', 'history', 'sunday', 'settings']) if (m[k]) draw[k]();
  if (m.app && !m.rune) draw.rune();
  if (m.app && !m.today && S.today) draw.today();
  if (m.app && !m.map && S.map && !S.map.img) draw.map();
  if (m.rows && popKey) openRow(popKey);
  if (m.settings && dlg.open && dlg.dataset.kind === 'source') openSource();
  if (m.ask === 'bless') { if (dlg.open) dlg.close(); openBless(); }
}
if (host) host.addEventListener('message', e => receive(e.data));
window.receive = receive;
fit();
document.fonts.ready.then(() => send('ready'));
