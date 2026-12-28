'use strict';
const el = id => document.getElementById(id);
const repo = 'https://github.com/Abreezey/ForkManta';
const query = new URLSearchParams(location.search).get('lang');
let zh = query ? query === 'zh' : navigator.language.startsWith('zh');
let step = 1;
const t = (cn, en) => zh ? cn : en;
const put = (id, value) => { el(id).textContent = value; };

const records = Array.from(el('rows').children);
for (let i = 0; i <= records.length; i++) {
  const button = document.createElement('button');
  button.addEventListener('click', () => { step = i; showStep(); });
  el('steps').append(button);
}

for (const row of records) {
  const name = document.createElement('div');
  name.append(document.createElement('span'), document.createElement('small'));
  const owner = document.createElement('span');
  owner.className = 'owner';
  owner.append(document.createElement('span'), el('risk').firstElementChild.cloneNode(true));
  row.append(name, owner);
}

const views = [
  ['home', '首页', 'Home', '工作台首页和内置实验', 'Desktop workbench and recorded cases'],
  ['trace', '传播溯源', 'Trace', '原件 A 读取副本 B 的第 7 条记录', 'Agent A reads record #7 written by B'],
  ['repair', '修复结果', 'Recovery', '恢复 8 条记忆，隔离 4 条，两侧分别答对订单号', 'Eight records restored, four quarantined. Both agents recall their own order.'],
  ['verify', '重导验证', 'Re-import', '五层重导检查通过，10 项输入一致', 'All five re-import checks passed with 10 matching inputs']
];
let activeView = 1;
function showView(index) {
  activeView = index;
  const [key, , , cn, en] = views[index];
  const path = 'images/desktop-' + key + '.jpg';
  el('original').href = path;
  el('screen').src = path;
  el('screen').alt = t(cn, en);
  Array.from(el('views').children).forEach((button, i) => {
    button.textContent = t(views[i][1], views[i][2]);
    button.setAttribute('aria-pressed', String(index === i));
  });
}
views.forEach((_, i) => {
  const button = document.createElement('button');
  button.onclick = () => showView(i);
  el('views').append(button);
});

function render() {
  put('desktopLink', t('工作台', 'Workbench'));
  put('desktopTitle', t('桌面工作台', 'Desktop workbench'));
  showView(activeView);
  document.documentElement.lang = t('zh-CN', 'en');
  document.title = t('ForkManta | n8n 记忆隔离实验室', 'ForkManta | n8n Memory Lab');
  put('language', t('English', '简体中文'));
  put('demoLink', t('实验回放', 'Replay'));
  put('checkLink', t('工作流检查', 'Workflow checker'));
  put('headline', t('n8n 记忆隔离实验室', 'n8n Memory Lab'));
  put('intro', t('追踪工作流副本之间的记忆串读。', 'Trace memory leaks between workflow copies.'));
  put('try', t('检查我的工作流', 'Check my workflow'));
  put('case', t('订单串读回放', 'Order mix-up replay'));
  put('answer', t('客户 A 的对话', 'Customer A’s conversation'));
  put('orders', t('A 的订单为 Maple8462，B 的订单为 Hazel3927。', 'A’s order is Maple8462. B’s is Hazel3927.'));
  put('question', t('我的订单号是多少？', 'What’s my order number?'));
  put('prefix', t('你的订单号是 ', 'Your order number is '));
  put('suffix', t('。', '.'));
  put('focus', t('客户 B 的记忆归属', 'Who holds B’s records?'));
  put('source', t('另一次 #5749 实验的合成订单回放，不调用模型。', 'A separate run of #5749 with synthetic orders. No live model calls.'));
  put('reportText', t('查看实验记录', 'View experiment'));
  el('report').href = repo + '/blob/main/docs/CASE_STUDY.md' + t('', '#english');
  put('install', t('安装完整版', 'Install ForkManta'));
  el('install').href = repo + t('#快速开始', '/blob/main/README_EN.md#quick-start');
  put('feedback', t('反馈问题，请勿附原始数据', 'Send feedback without private data'));
  const onCloudflare = location.hostname.endsWith('.pages.dev');
  const base = onCloudflare ? 'https://abreezey.github.io/ForkManta/' : 'https://forkmanta.pages.dev/';
  put('mirror', onCloudflare ? t('切换至 GitHub Pages', 'Open on GitHub Pages') : t('切换至 Cloudflare', 'Open on Cloudflare'));
  el('mirror').href = base + '?lang=' + t('zh', 'en') + sectionHash();
  put('checkTitle', t('检查你的 n8n 工作流', 'Check your n8n workflow'));
  put('scope', t('检查固定会话键，或对比原件和副本。', 'Check for fixed session keys or compare two workflows.'));
  put('drag', t('拖入一至两份 JSON 文件', 'Drop one or two JSON files here'));
  put('choose', t('选择文件', 'Choose files'));
  put('sample', t('试用示例', 'Try a sample'));
  put('clear', t('清空结果', 'Clear results'));
  put('output', t('检查结果', 'Results'));
  put('privacy', t('文件仅在本地解析。请使用脱敏副本，每份最多 5 MB。', 'Files stay in your browser. Use sanitized exports up to 5 MB each.'));
  put('limits', t('仅静态检查 Simple Memory、Postgres Chat Memory 和 Redis Chat Memory。配置相同还需核对数据库、实际会话键和授权范围。', 'Static checks cover Simple Memory, Postgres Chat Memory and Redis Chat Memory. Verify the database, actual keys and access permissions separately.'));
  const labels = t(['错误改派', '归还订单', '归还回复', '归还偏好'], ['Misassigned', 'Return order', 'Return reply', 'Return preference']);
  Array.from(el('steps').children).forEach((button, i) => { button.textContent = labels[i]; });
  const names = t(['订单消息', '客服确认', '换货偏好'], ['Order message', 'Agent confirmation', 'Exchange preference']);
  records.forEach((row, i) => {
    const name = row.children[1];
    name.firstChild.textContent = names[i] + ' #' + [7, 8, 3][i];
    name.lastChild.textContent = i === 2 ? t('使用绿色纸盒', 'Use a green box') : 'Hazel3927';
  });
  showStep();
  display();
}

function showStep() {
  const remaining = records.length - step;
  records.forEach((row, i) => {
    const assigned = i < step;
    const owner = row.lastChild;
    owner.firstChild.textContent = t('客户 ', 'Customer ') + (assigned ? 'B' : 'A');
    mark(owner, assigned);
  });
  Array.from(el('steps').children).forEach((b,i) => b.setAttribute('aria-pressed', String(step === i)));
  mark(el('result'), step > 0);
  mark(el('risk'), remaining === 0);
  put('order', step === 0 ? 'Hazel3927' : 'Maple8462');
  put('correct', step ? t('答对了', 'Correct') : t('答错了', 'Incorrect'));
  put('status', remaining ? t(remaining + ' 条越权', remaining + ' unauthorized') : t('归属正确', 'All returned'));
  put('why', t([
    '三条记录都错分给了 A。客服报出了 B 的订单号，B 自己却查不到订单。',
    'A 答对了，但客服的确认回复 #8 仍把 B 的订单号带进了模型上下文。',
    '模型这次没看到 B 的订单号，但 A 仍然能读取 B 的换货偏好 #3。',
    '三条记忆已归还。8 条恢复记录通过核验，另有 4 条隔离待审。重启后双方都记得自己的订单。'
  ],[
    'All three records went to A. A received B’s order number, while B could no longer recall it.',
    'A got the right answer, but confirmation #8 still carried B’s order number into the model context.',
    'The order number left the model context. A could still read B’s packaging preference in record #3.',
    'All eight restored records passed. Four others stayed quarantined. Both agents recalled their orders after restart.'
  ])[step]);
  put('nextText', step === 3 ? t('从头回放', 'Start over') : t('归还下一条', 'Return next record'));
  el('next').querySelector('use').setAttribute('href', step === 3 ? '#replay' : '#forward');
}

function mark(element, ok) {
  element.classList.toggle('ok', ok);
  element.querySelector('use').setAttribute('href', ok ? '#checkmark' : '#warning');
}

const kinds = new Map([['memoryBufferWindow','Simple Memory'], ['memoryPostgresChat','Postgres'], ['memoryRedisChat','Redis']]);
function inspect(workflow) {
  if (!Array.isArray(workflow?.nodes) || workflow.nodes.some(n => typeof n?.type !== 'string')) throw new Error();
  const rows = [];
  workflow.nodes.forEach((node, i) => {
    const kind = kinds.get(node.type.split('.').pop());
    if (!kind || node.disabled) return;
    const p = node.parameters || {};
    const custom = p.sessionIdType === 'customKey' ||
      (!p.sessionIdType && (node.typeVersion == null || Number(node.typeVersion) < 1.2));
    const key = custom && typeof p.sessionKey === 'string' ? p.sessionKey : '';
    const table = kind === 'Postgres' ? p.tableName ?? 'n8n_chat_histories' : '';
    const binding = key && typeof table === 'string' ? JSON.stringify([kind,table,key]) : null;
    rows.push({kind, index:i+1, binding, mode:!key.trim() ? 'unknown' : key.startsWith('=') ? 'expression' : 'fixed'});
  });
  return rows;
}

let data = [], state = '', generation = 0;
function display() {
  const out = el('findings');
  out.parentElement.hidden = !state;
  out.replaceChildren();
  function report(title, detail) {
    const p = document.createElement('p');
    const b = document.createElement('b');
    b.textContent = title;
    p.append(b, '  ', detail);
    out.append(p);
  }
  if (!state) return;
  if (state === 'error') return report(t('无法分析','Unable to analyze'),t('请选择 1 至 2 份有效的 n8n 工作流 JSON，每份需包含 nodes 数组且不超过 5 MB。','Choose one or two valid n8n exports with a nodes array, up to 5 MB each.'));
  if (state === 'sample') report(t('示例配置','Illustrative example'),t('两个 Postgres 节点把同一段表达式当作固定文本。','Two Postgres nodes use the same expression as literal text.'));
  const first = new Set(data[0].map(r => r.binding).filter(Boolean));
  const common = new Set((data[1] || []).map(r => r.binding).filter(k => first.has(k)));
  data.forEach((rows,i) => {
    const label = t('工作流 ','Workflow ') + (i+1);
    if (!rows.length) report(label, t('未识别到支持的启用记忆节点，无法判断。','No supported active memory node found. Isolation unknown.'));
    for (const r of rows.slice(0,50)) {
      const messages = {
        fixed:t('会话键为固定文本。如果需要区分客户，请检查 Fixed / Expression，并用两个测试身份核对实际键。','Literal key. Check Fixed vs Expression and verify resolved keys with two test identities.'),
        unknown:t('默认键或配置未解析，请检查上游 sessionId。','Default or unresolved key. Inspect the upstream sessionId.'),
        expression:t('使用表达式。请核对每个客户的实际键，特别是缺失字段时的回退值。','Expression detected. Check resolved keys and fallback values for different customers.')
      };
      const cross = common.has(r.binding) ? t('两份工作流存在相同键配置。','Both workflows have matching key settings. ') : '';
      report(label + ' / #' + r.index + ' ' + r.kind, cross + messages[r.mode]);
    }
    if (rows.length > 50) report(label, t('仅列出前 50 个节点。','Showing the first 50 matches.'));
  });
}
el('choose').onclick = () => el('files').click();
el('files').onchange = event => {
  analyze(Array.from(event.target.files));
  event.target.value = '';
};
const drop = el('drop');
drop.ondragover = event => { event.preventDefault(); drop.classList.add('over'); };
drop.ondragleave = event => { if (!drop.contains(event.relatedTarget)) drop.classList.remove('over'); };
drop.ondrop = event => {
  event.preventDefault();
  drop.classList.remove('over');
  analyze(Array.from(event.dataTransfer.files));
};
async function analyze(files) {
  const ticket = ++generation;
  data = []; state = ''; display();
  try {
    if (!files.length || files.length > 2 || files.some(f => f.size > 5000000)) throw new Error();
    const raw = await Promise.all(files.map(async f => JSON.parse(await f.text())));
    const pair = raw.length === 1 && !raw[0]?.nodes && raw[0]?.A && raw[0]?.B;
    const results = (pair ? [raw[0].A, raw[0].B] : raw).map(inspect);
    if (ticket !== generation) return;
    data = results; state = 'file';
  } catch {
    if (ticket !== generation) return;
    state = 'error';
  }
  display();
  revealResults();
}
function revealResults() {
  el('findings').parentElement.scrollIntoView({block:'start'});
}
el('clear').onclick = () => {
  generation++;
  data = [];
  state = '';
  display();
  el('choose').focus();
};
el('sample').onclick = () => {
  generation++;
  data = [1,2].map(() => inspect({nodes:[{type:'@n8n/n8n-nodes-langchain.memoryPostgresChat', parameters:{sessionIdType:'customKey', sessionKey:'{{ $json.sessionId }}'}}]}));
  state = 'sample'; display(); revealResults();
};
el('lang').onclick = () => {
  zh = !zh;
  const url = new URL(location.href);
  url.searchParams.set('lang', t('zh', 'en'));
  history.replaceState(null, '', url);
  render();
};
function sectionHash() {
  return ['#desktop', '#demo', '#check'].includes(location.hash) ? location.hash : '';
}
window.addEventListener('hashchange', () => {
  el('mirror').hash = sectionHash();
});
el('next').onclick = () => { step = (step+1)%4; showStep(); };
render();
