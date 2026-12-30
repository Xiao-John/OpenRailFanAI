const $ = selector => document.querySelector(selector);
const $$ = selector => document.querySelectorAll(selector);
const cdn = 'https://d3ozxrdoeaixxv.cloudfront.net';

function element(tag, text, style) {
  const node = document.createElement(tag);
  if (style) node.className = style;
  if (text) node.textContent = text;
  return node;
}

function link(text, url, style) {
  const anchor = element('a', text, style);
  anchor.href = url;
  return anchor;
}

function setNav(open) {
  $('#nav').classList.toggle('open', open);
  $('#menu').setAttribute('aria-expanded', String(open));
}
$('#menu').onclick = event => {
  const open = !$('#nav').classList.contains('open');
  setNav(open);
  if (open && event.detail === 0) $('#nav a').focus();
};
document.addEventListener('focusin', event => {
  if (!event.target.closest('#nav, #menu') && $('#nav').classList.contains('open')) setNav(false);
});
document.addEventListener('click', event => {
  if (!event.target.closest('#menu')) setNav(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && $('#nav').classList.contains('open')) {
    setNav(false);
    $('#menu').focus();
  }
});

const navLinks = [...$$('#nav a'), $('.top-download')].sort((a,b) => $(a.hash).offsetTop - $(b.hash).offsetTop);
function highlightSection() {
  const atEnd = window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2;
  const active = atEnd ? navLinks.at(-1) :
    navLinks.findLast(a => $(a.hash).getBoundingClientRect().top <= 110);
  for (const a of navLinks) {
    if (a === active) a.setAttribute('aria-current', 'location');
    else a.removeAttribute('aria-current');
  }
}
window.addEventListener('scroll', highlightSection, {passive: true});
highlightSection();

$('#copy-group').onclick = async () => {
  const number = $('#qq');
  try {
    await navigator.clipboard.writeText(number.textContent);
    $('#copy-state').textContent = '已复制群号，打开 QQ 搜索即可加群。';
  } catch {
    const range = document.createRange();
    range.selectNodeContents(number);
    const selection = getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    $('#copy-state').textContent = '已选中群号，请手动复制。';
  }
};

async function getJSON(path) {
  const response = await fetch(path, {signal: AbortSignal.timeout(15000)});
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

function retry(container, message, load) {
  const button = element('button', '重新加载', 'link');
  button.onclick = load;
  container.replaceChildren(message, button);
}

function size(bytes) {
  return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + ' MB' : (bytes / 1024).toFixed(1) + ' KB';
}

function mirrorPath(slug, release, asset) {
  return '/releases/' + [slug, release.tag_name, asset.name].map(encodeURIComponent).join('/');
}

function mirrors(path, label = '') {
  const sources = element('div', '', 'sources');
  sources.append(link(label + 'CloudFront', cdn + path), link(label + 'Cloudflare', path));
  return sources;
}

function files(slug, releases) {
  const list = document.createDocumentFragment();
  for (const rel of releases) {
    for (const asset of rel.assets.filter(a => !a.name.endsWith('.sha256'))) {
      const path = mirrorPath(slug, rel, asset);
      const file = element('div', '', 'file');
      const meta = [rel.tag_name, size(asset.size), rel.published_at?.slice(0,10)].filter(Boolean);
      file.append(element('strong', asset.name), element('small', meta.join(' · ')));
      const sources = mirrors(path);
      if (slug === 'openrailfanai' && asset.browser_download_url?.startsWith('https://github.com/')) {
        sources.append(link('GitHub', asset.browser_download_url));
      }
      file.append(sources);
      const hash = asset.digest?.replace(/^sha256:/, '');
      if (hash) file.append(element('code', 'SHA-256  ' + hash));
      if (rel.assets.some(a => a.name === asset.name + '.sha256')) {
        file.append(mirrors(path + '.sha256', '校验 · '));
      }
      list.append(file);
    }
  }
  return list;
}

function renderProduct(id, slug, versions, label, note) {
  const [latest] = versions;
  if (!latest) {
    $(id).textContent = '暂无公开安装包';
    return;
  }
  const asset = latest.assets[0];
  const primary = link(label, mirrorPath(slug, latest, asset), 'btn');
  primary.prepend($('.top-download .icon').cloneNode(true));
  primary.download = asset.name;
  const details = element('details');
  details.append(element('summary', '更多版本、下载线路与文件校验'), files(slug, versions));
  const meta = [latest.tag_name, size(asset.size), latest.published_at?.slice(0,10)].filter(Boolean);
  $(id).replaceChildren(primary, element('div', meta.join(' · '), 'meta'));
  if (note) $(id).append(element('div', note, 'meta'));
  $(id).append(details);
  if (id === '#macos' && $('#mac-first-open')) $(id).append($('#mac-first-open').content.cloneNode(true));
  if (id === '#android') $('#open-version').textContent = latest.tag_name;
}

// A GitHub fallback can contain older versions and interleaved dictionary releases.
// Select the two application tags once, before splitting the desktop platforms.
function recent(releases, pattern, count) {
  const unique = new Map();
  for (const release of releases) {
    if (pattern.test(release.tag_name) && release.assets.length) unique.set(release.tag_name, release);
  }
  return [...unique.values()].sort((a, b) =>
    b.tag_name.localeCompare(a.tag_name, 'en', {numeric: true})
  ).slice(0, count);
}

function packages(release, names) {
  const byName = new Map(release.assets.map(asset => [asset.name, asset]));
  const assets = names.filter(name => byName.has(name)).flatMap(name =>
    [byName.get(name), byName.get(name + '.sha256')].filter(Boolean)
  );
  return {...release, assets};
}

function desktopRelease(release, platform) {
  const prefix = 'RailFanAI-' + release.tag_name.slice(1) + '-Pro-' + platform;
  return packages(release, platform === 'Windows-x64'
    ? [prefix + '-Setup.exe', prefix + '.zip']
    : [prefix + '.dmg', prefix + '.zip']);
}

async function loadReleases(slug) {
  const open = slug === 'openrailfanai';
  const container = $(open ? '#android' : '#desktop');
  container.textContent = '正在获取安装包…';
  if (open) $('#dict').textContent = '正在获取词典…';
  try {
    const feed = await getJSON('/releases/' + slug + '/releases.json');
    const releases = feed.filter(r => typeof r?.tag_name === 'string' && !r.draft && !r.prerelease && Array.isArray(r.assets))
      .map(r => ({...r, assets:r.assets.filter(a => typeof a?.name === 'string' && (!a.state || a.state === 'uploaded'))}));
    const appTag = /^v\d+\.\d+\.\d+$/;
    if (open) {
      const data = recent(releases.filter(r => r.assets.some(a => a.name === 'dict.db.gz')),
        /^data-\d{8}(?:-\d{1,6})?$/, 1);
      $('#dict').replaceChildren(data.length ? files(slug, data) : '暂无离线词典');
      const android = releases.map(r => packages(r, r.assets.map(a => a.name).filter(n => /\.apk$/i.test(n))));
      renderProduct('#android', slug, recent(android, appTag, 2), '下载 Android 安装包');
    } else {
      const desktop = recent(releases.map(r => {
        const mac = desktopRelease(r, 'macOS-arm64');
        const windows = desktopRelease(r, 'Windows-x64');
        return {...r, mac, windows, assets:[...mac.assets, ...windows.assets]};
      }), appTag, 2);
      $('#version').textContent = desktop[0]?.tag_name || '';
      const mac = desktop.map(r => r.mac).filter(r => r.assets.length);
      const dmg = mac[0]?.assets[0].name.endsWith('.dmg');
      const windows = desktop.map(r => r.windows).filter(r => r.assets.length);
      const setup = windows[0]?.assets[0].name.endsWith('-Setup.exe');
      const platforms = [
        ['macos', mac, dmg ? '下载 macOS 版 DMG' : '下载 macOS 版 ZIP',
          'macOS 14 及以上 · Apple Silicon · ' + (dmg ? '打开 DMG' : '解压 ZIP') +
          '，将 RailFanAI 拖入「应用程序」。本地签名，未经 Apple 公证。'],
        ['windows', windows, setup ? '下载 Windows 安装向导' : '下载 Windows 便携版',
          setup ? 'Windows x64 · 先退出旧版，双击以 -Setup.exe 结尾的文件，按提示安装。完成后从开始菜单打开 RailFanAI。'
            : 'Windows x64 · 完整解压 ZIP 后运行文件夹中的 RailFanAI.exe。'],
      ];
      container.replaceChildren();
      for (const [id, matching, label, note] of platforms) {
        if (!matching.length) continue;
        const slot = element('div');
        slot.id = id;
        container.append(slot);
        renderProduct('#' + id, slug, matching, label, note);
      }
      if (!container.children.length) container.textContent = '暂无公开的桌面版安装包';
    }
  } catch (error) {
    const again = () => loadReleases(slug);
    if (!open && error.message === 'HTTP 404') {
      container.replaceChildren(element('span', '暂无公开的桌面版安装包', 'pending'));
      return;
    }
    retry(container, '暂时无法读取版本清单。', again);
    if (open) {
      container.append(link('前往 GitHub Releases ↗', 'https://github.com/Xiao-John/OpenRailFanAI/releases', 'link'));
      retry($('#dict'), '暂时无法读取词典清单。', again);
    }
  }
}

async function loadGTFS() {
  $('#gtfs').textContent = '正在读取数据包…';
  try {
    const slug = 'chinese-railway-gtfs';
    const data = await getJSON('/releases/' + slug + '/latest.json');
    $('#gtfs').replaceChildren(!data.draft && !data.prerelease && data.assets.length
      ? files(slug, [data]) : '暂无数据包');
  } catch {
    retry($('#gtfs'), '暂时无法读取数据包。', loadGTFS);
  }
}

let archive;
const result = $('#result');
const query = $('#query');
const percent = value => (value * 100).toFixed(1) + '%';
const minutes = value => value + ' 分';
const number = value => value.toLocaleString('zh-CN');

function showStats() {
  if (!archive) return;
  const term = query.value.trim().normalize('NFKC').toUpperCase().replace(/站$/, '');
  const {trains, stations = {}} = archive;
  const station = Object.hasOwn(stations, term) ? [term, stations[term]] :
    Object.entries(stations).find(([, stat]) => stat.name === term);
  const isTrain = Object.hasOwn(trains, term);
  const stat = isTrain ? trains[term] : station?.[1];
  if (!stat) {
    result.textContent = term ? '本期归档中没有找到「' + term + '」的停站记录。' : '请输入车次或车站。';
    return;
  }
  const grid = element('div', '', 'stats');
  const metrics = [
    ['历史准点率', percent(stat.ontime_rate)], ['平均晚点', minutes(stat.avg_delay_min)],
    ['P90 晚点', minutes(stat.p90_min)], ['最大晚点', minutes(stat.max_min)], ['停站样本', number(stat.samples)]
  ];
  for (const [label, value] of metrics) {
    const item = element('div');
    item.append(element('small', label), value);
    grid.append(item);
  }
  result.replaceChildren(isTrain ? term + ' 次' : stat.name + '站 · ' + station[0], grid);
}

$('#lookup').onsubmit = event => {
  event.preventDefault();
  showStats();
};
for (const button of $$('.examples button')) {
  button.onclick = () => {
    query.value = button.textContent;
    showStats();
  };
}

async function loadHistory() {
  const coverage = $('#coverage');
  $('#ranking').hidden = true;
  result.textContent = '正在读取历史归档…';
  try {
    const data = await getJSON('/delays/summary.json');
    const rows = Object.entries(data.trains).sort(([,a], [,b]) =>
      b.avg_delay_min - a.avg_delay_min || b.max_min - a.max_min).slice(0,12);
    if (!rows.length && !Object.keys(data.stations || {}).length) {
      result.textContent = '本期归档暂无停站记录。';
      return;
    }
    const dates = data.dates_covered;
    const date = d => d.replace(/^(\d{4})(\d{2})(\d{2})$/, '$1.$2.$3');
    const summary = [
      dates.length && date(dates[0]) + ' – ' + date(dates.at(-1)) + '（' + dates.length + ' 天）',
      number(data.trains_covered) + ' 个车次',
      data.stations_covered && number(data.stations_covered) + ' 座车站',
      number(data.total_telemetry_stops) + ' 条停站记录'
    ];
    coverage.textContent = summary.filter(Boolean).join(' · ');
    if (data.generated_at) coverage.append(element('small', '归档更新于 ' + data.generated_at.replace('T', ' ').slice(0, 16)));
    $('tbody').replaceChildren();
    for (const [code, stat] of rows) {
      const tr = element('tr');
      for (const value of [code, number(stat.samples), percent(stat.ontime_rate), minutes(stat.avg_delay_min),
        minutes(stat.p90_min), minutes(stat.max_min)]) tr.append(element('td', value));
      $('tbody').append(tr);
    }
    $('#ranking').hidden = !rows.length;
    archive = data;
    if (!query.value) query.value = Object.hasOwn(data.trains, 'G1') ? 'G1' : rows[0]?.[0] || Object.keys(data.stations)[0];
    showStats();
  } catch {
    retry(result, '暂时无法连接正晚点归档。', loadHistory);
  }
}

if (location.protocol === 'file:') {
  // The demo can run from a local copy. Live catalogs and checkout need the Pages worker.
  const website = 'https://railfanai.pages.dev/';
  for (const anchor of $$('a[href^="/"]')) {
    anchor.href = new URL(anchor.getAttribute('href'), website);
  }
  for (const [id, section, label] of [
    ['#desktop', 'downloads', '前往官网下载桌面版'],
    ['#android', 'free', '前往官网下载 Android 版'],
    ['#dict', 'data', '前往官网查看离线词典'],
    ['#gtfs', 'data', '前往官网查看线路数据'],
    ['#result', 'delays', '前往官网查询历史正晚点']
  ]) {
    $(id).replaceChildren(link(label, website + '#' + section, 'link'));
  }
  for (const control of $$('#lookup, .examples, #ranking')) control.hidden = true;
} else {
  loadReleases('openrailfanai');
  loadReleases('railfanai');
  loadGTFS();
  loadHistory();
}
