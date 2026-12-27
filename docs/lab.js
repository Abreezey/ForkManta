'use strict';
const el = id => document.getElementById(id);
const repo = 'https://github.com/Abreezey/ForkManta';
const query = new URLSearchParams(location.search).get('lang');
let zh = query ? query === 'zh' : navigator.language.startsWith('zh');
let step = 1;
const t = (cn, en) => zh ? cn : en;
const put = (id, value) => { el(id).textContent = value; };

function render() {
  document.documentElement.lang = t('zh-CN', 'en');
  put('lang', t('English', '简体中文'));
  put('demoLink', t('案例回放', 'Replay'));
  put('checkLink', t('检查工作流', 'Check a workflow'));
  put('headline', t('订单答对了，隐私还在泄露吗？', 'Right answer. Wrong customer’s data?'));
  put('intro', t('两份客服工作流共用了会话键。我们把 B 的三条记录错分给 A，再逐条纠正。选择下方步骤，看看模型还能读到什么。', 'Two n8n agents shared a session key. We assigned three of B’s records to A, then corrected them one by one.'));
  put('case', t('01   /   订单串读实验', '01   /   Cross-customer order leak'));
  put('recording', t('实验回放    /    合成订单', 'Recorded run    /    Synthetic orders'));
  put('a', t('客户 A 的订单', 'Customer A'));
  put('b', t('客户 B 的订单', 'Customer B'));
  put('focus', t('B 的记录   →   当前归属', 'B’s records   →   Assigned to'));
  put('answer', t('客服 A 回答的订单号', 'Agent A’s reply'));
  put('source', t('依据 n8n 模板 #5749 的隔离实验绘制。页面不重新调用模型。', 'Illustrated from a sandbox run of n8n template #5749. No live model calls.'));
  put('report', t('查看实验记录 ↗', 'Read the experiment ↗'));
  el('report').href = repo + '/blob/main/docs/CASE_STUDY.md' + t('', '#english');
  put('install', t('安装完整版 ↗', 'Install ForkManta ↗'));
  el('install').href = repo + t('#快速开始', '/blob/main/README_EN.md#quick-start');
  put('feedback', t('反馈问题，请勿附原始数据 ↗', 'Give feedback without private data ↗'));
  const mirror = el('mirror');
  if (mirror) {
    const onCloudflare = location.hostname.endsWith('.pages.dev');
    const base = onCloudflare ? 'https://abreezey.github.io/ForkManta/' : 'https://forkmanta.pages.dev/';
    mirror.textContent = onCloudflare ? t('切换至 GitHub Pages ↗', 'Open on GitHub Pages ↗') : t('切换至 Cloudflare ↗', 'Open on Cloudflare ↗');
    mirror.href = base + '?lang=' + t('zh', 'en') + (location.hash === '#check' ? '#check' : '');
  }
  put('checkTitle', t('检查你的 n8n 工作流', 'Check your n8n workflow'));
  put('scope', t('选择一份导出的 JSON 检查固定会话键，或同时选择原件和副本，对比记忆配置。', 'Pick one exported JSON file to check for fixed session keys, or select two to compare memory settings.'));
  put('choose', t('选择 JSON 文件', 'Choose JSON files'));
  put('sample', t('使用示例', 'Try a sample'));
  put('clear', t('清空', 'Clear'));
  put('privacy', t('仅在本页内存中解析，不上传、不保存、不运行表达式。请使用脱敏副本，每份最多 5 MB。', 'Processed in this tab only. No uploads, storage or expression execution. Use sanitized copies, up to 5 MB each.'));
  put('limits', t('仅静态检查 Simple Memory、Postgres Chat Memory 和 Redis Chat Memory。配置相同还需核对数据库、实际会话键和授权范围。', 'Static checks cover Simple Memory, Postgres Chat Memory and Redis Chat Memory. Confirm the backend, runtime keys and intended access before drawing conclusions.'));
  el('steps').replaceChildren();
  t(['错误改派', '纠正 #7', '再纠正 #8', '再纠正 #3'], ['Misassign', 'Fix #7', 'Also fix #8', 'Also fix #3']).forEach((name, i) => {
    const button = document.createElement('button');
    button.textContent = '0' + (i+1) + '  /  ' + name;
    button.onclick = () => { step = i; showStep(); };
    el('steps').append(button);
  });
  showStep();
  display();
}

function showStep() {
  const bad = step < 3;
  const names = t(['订单输入','确认回复','换货偏好'], ['Order message','Confirmation','Returns preference']);
  el('rows').replaceChildren();
  [7, 8, 3].forEach((number, i) => {
    const row = document.createElement('div');
    row.className = 'row';
    const index = document.createElement('b');
    index.textContent = '#' + number;
    const owner = document.createElement('span');
    owner.textContent = i < step ? 'B' : 'A';
    if (i >= step) owner.className = 'coral';
    row.append(index, names[i], owner);
    el('rows').append(row);
  });
  Array.from(el('steps').children).forEach((b,i) => b.setAttribute('aria-pressed', String(step === i)));
  for (const id of ['result','flow']) el(id).classList.toggle('coral',bad);
  put('order',step === 0 ? 'Hazel3927' : 'Maple8462');
  put('status',t('仍越权可读 ' + (3-step) + ' 条', (3-step) + ' unauthorized ' + (step === 2 ? 'record' : 'records')));
  put('why',t([
    '客服 A 报出了 B 的订单号。B 自己反而无法复述订单。先把订单输入 #7 还给 B。',
    'A 答对了，但模型的上下文里还有 B 的订单号。它藏在客服的确认回复 #8 里。',
    '这次输入模型的上下文已不含 B 的订单号，但 A 还有权读取 B 的换货偏好 #3。',
    '三条记录均已归还 B。8 条恢复记录通过归属检查，另有 4 条隔离待审。重启后双方都记得自己的订单。'
  ],[
    'A quoted B’s order. B could no longer recall it. Return the original order message (#7) to B.',
    'A got the answer right, but B’s order number still reached the model inside the confirmation message (#8).',
    'B’s order left the model context, yet A could still access B’s packaging preference (#3).',
    'All eight restored records passed ownership checks. Four others stayed quarantined. Both agents recalled their orders after restart.'
  ])[step]);
  put('next',step === 3 ? t('从头回放 ↺','Start over ↺') : t('纠正下一条 →','Fix next record →'));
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
el('files').onchange = async event => {
  const files = Array.from(event.target.files);
  event.target.value = '';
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
};
el('clear').onclick = () => { generation++; data = []; state = ''; display(); };
el('sample').onclick = () => {
  generation++;
  data = [1,2].map(() => inspect({nodes:[{type:'@n8n/n8n-nodes-langchain.memoryPostgresChat', parameters:{sessionIdType:'customKey', sessionKey:'{{ $json.sessionId }}'}}]}));
  state = 'sample'; display();
};
el('lang').onclick = () => { zh = !zh; render(); };
window.addEventListener('hashchange', () => {
  const mirror = el('mirror');
  if (mirror) mirror.hash = location.hash === '#check' ? 'check' : '';
});
el('next').onclick = () => { step = (step+1)%4; showStep(); };
render();
