import markdownIt from './markdown-it-15.0.3.min.mjs';

const byId = (id) => document.getElementById(id);
const state = { tasks: [], task: null, busy: false, demoFaults: false, user: null };
let closeMessageEditor;
const outcomes = { failed: '失败', succeeded: '成功', unknown: '结果未知' };
const registrationLabels = { registered: '已登记', unregistered: '未登记', unavailable: '看不到登记状态' };
const attemptLabel = (attempt) => registrationLabels[attempt.registration_status] ?? outcomes[attempt.outcome];
const ticketStatuses = { open: '待处理', closed: '已关闭' };
const ticketCategories = { vpn: 'VPN', account: '企业账号', software: '办公软件' };
const labels = { os: '操作系统', client_version: '客户端', error_code: '错误码', device_id: '设备编号' };
const markdown = markdownIt({ html: false, breaks: true });
markdown.validateLink = (url) => /^https?:\/\//i.test(url);
markdown.renderer.rules.image = (tokens, index) => markdown.utils.escapeHtml(tokens[index].content);
const errors = {
  INVALID_REQUEST: '请检查输入和草稿编号。', TASK_BUSY: '该任务正在处理，请稍后重试。',
  TICKET_DRAFT_SUPERSEDED: '草稿已过期，请根据最新对话重新拟单。',
  TICKET_DRAFT_NOT_FOUND: '该草稿已被替换，请查看当前任务。',
  NO_PREPARED_ACTION: '此任务还没有已授权的建单动作。',
  MODEL_BUDGET_EXHAUSTED: '本轮已达到模型调用上限，可以继续追问。',
  TASK_TIMEOUT: '本轮处理超时。输入已保留，可以重试。',
  REQUEST_TIMEOUT: '等待服务响应超时。请刷新任务确认结果后再试。',
  TURN_NO_LONGER_LATEST: '对话已更新。请刷新任务后再编辑。',
  TURN_ALREADY_AUTHORIZED: '这次编辑涉及已确认的工单，请查看工单进度。',
};

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function markdownContent(text) {
  const element = node('div', undefined, 'markdown');
  element.innerHTML = markdown.render(text);
  return element;
}

function button(label, callback, className) {
  const element = node('button', label, className);
  element.type = 'button';
  element.addEventListener('click', callback);
  return element;
}

async function api(path, data) {
  const options = data === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  };
  try {
    const response = await fetch(`/api${path}`, {
      ...options, cache: 'no-store',
      // Allow the server's own ask deadline to return a more specific error first.
      signal: AbortSignal.timeout(data === undefined ? 15_000 : 255_000),
    });
    const body = await response.json();
    if (response.status === 401 && path !== '/session/login') location.reload();
    if (!response.ok) throw new Error(body.error_code ?? body.result?.error_code ?? 'REQUEST_FAILED');
    return body;
  } catch (error) {
    if (error.name === 'TimeoutError') throw new Error('REQUEST_TIMEOUT');
    throw error;
  }
}

function status(message, error = false) {
  const display = byId('status');
  display.textContent = message;
  display.classList.toggle('error', error);
}

async function act(message, callback) {
  if (state.busy) return;
  state.busy = true;
  status(message);
  document.querySelectorAll('button, input[type="checkbox"]').forEach((control) => { control.disabled = true; });
  document.querySelectorAll('textarea, input:not([type="checkbox"])').forEach((control) => { control.readOnly = true; });
  try {
    await callback();
    status('');
  } catch (error) {
    status(errors[error.message] ?? '操作暂未返回结果，请刷新任务状态后再试。', true);
  } finally {
    state.busy = false;
    document.querySelectorAll('button, input[type="checkbox"]').forEach((control) => { control.disabled = false; });
    document.querySelectorAll('textarea, input:not([type="checkbox"])').forEach((control) => { control.readOnly = false; });
  }
}

const taskPath = () => `/tasks/${encodeURIComponent(state.task.task_id)}`;

async function syncTasks() {
  const data = await api('/tasks');
  state.tasks = data.tasks;
  state.demoFaults = data.demo_faults;
  state.vpnDemo = data.vpn_demo;
  byId('mode').textContent = data.backend === 'live' ? '真实模型' : '离线检索';
  return data.tasks;
}

async function selectTask(id) {
  state.task = await api(`/tasks/${encodeURIComponent(id)}`);
  localStorage.setItem(taskStorageKey(), id);
  render();
}

function setFeedback(open, step) {
  byId('feedback').hidden = !open;
  byId('toggle-feedback').setAttribute('aria-expanded', String(open));
  if (step) byId('attempted-step').value = step;
  if (open) byId('attempted-step').focus();
}

function clearComposer() {
  byId('question').value = '';
  byId('attempted-step').value = '';
  setFeedback(false);
}

function renderTasks() {
  const tasks = state.tasks.map((task) => {
    const entry = button(task.title ?? '未开始的任务', () => act('正在加载任务…', async () => {
      await selectTask(task.task_id);
      clearComposer();
    }), 'task-link');
    if (task.task_id === state.task?.task_id) entry.setAttribute('aria-current', 'true');
    return entry;
  });
  byId('tasks').replaceChildren(...tasks);
}

function decisionDetails(turn) {
  const trace = turn.decision_trace;
  const source = { model: '模型决定', runbook: '程序按手册分流', fixed_retrieval: '固定检索' };
  const tools = {
    search_knowledge: '检索手册', get_business_flow: '完整读取手册流程',
    get_service_status: '查询服务状态', get_my_devices: '查询设备',
    list_my_tickets: '查询工单列表', get_ticket: '查询工单',
    submit_answer: '校验模型答复',
  };
  const outcomesByRoute = {
    clarification: '追问缺失信息', procedure: '提供下一步', escalation: '建议转人工',
    service_outage: '暂停设备侧排查', service_status_unknown: '服务状态待确认',
    resolved: '记录连接恢复', draft: '生成待确认草稿', answer: '回复用户',
  };
  const serviceStates = { operational: '正常', outage: '整体故障', unknown: '待确认' };
  const details = node('details', undefined, 'decision-trace');
  details.append(node('summary', `决策轨迹 · ${source[trace.source] ?? trace.source}`));
  const list = node('ol');
  if (turn.reported_attempt) {
    list.append(node('li', `用户登记：${turn.reported_attempt.step} · ${attemptLabel(turn.reported_attempt)}`));
  }
  for (const entry of trace.tools) {
    const label = tools[entry.tool] ?? '工具调用';
    const observation = entry.tool === 'get_service_status' && trace.service;
    const value = observation
      ? ` · ${observation.is_mock ? '演示状态' : '状态'}：${serviceStates[observation.status] ?? observation.status}`
      : '';
    list.append(node('li', `${label}${entry.error_code ? '未成功' : ''}${value}`));
  }
  if (turn.evidence_ids.length) list.append(node('li', `引用 ${turn.evidence_ids.length} 条证据，原文见下方证据卡。`));
  list.append(node('li', outcomesByRoute[trace.outcome] ?? '回复用户'));
  details.append(list, node('p', `本轮模型调用 ${trace.calls} 次`, 'muted'));
  return details;
}

function renderMessages() {
  const messages = byId('history');
  const history = state.task?.history ?? [];
  closeMessageEditor = null;
  messages.replaceChildren();
  if (!history.length) {
    const welcome = node('div', undefined, 'welcome');
    welcome.append(node('h3', '遇到了什么问题？'), node('p', '描述故障，也可以带上操作系统、客户端版本和报错。', 'muted'));
    welcome.append(button('填入 VPN E102 示例', () => {
      byId('question').value = state.vpnDemo.question;
      byId('question').focus();
    }));
    welcome.append(button('填入账号 A401 示例', () => {
      byId('question').value = '登录公司账号报错 A401，提示账号锁定。先记录，暂不提供操作建议。';
      byId('question').focus();
    }));
    welcome.append(button('填入软件权限示例', () => {
      byId('question').value = 'Windows 11 上的办公软件 Project 提示没权限，怎么处理？';
      byId('question').focus();
    }));
    messages.append(welcome);
    return;
  }
  const latestTurnId = history.at(-1).turn_id;
  const draft = state.task.ticket_draft;
  let context;
  for (const turn of history) {
    if (context !== undefined && context !== turn.context_revision) {
      messages.append(node('p', '已切换设备上下文', 'context-change'));
    }
    context = turn.context_revision;
    const user = node('article', undefined, 'bubble user');
    const userHeader = node('header', undefined, 'user-message-header');
    userHeader.append(node('p', '你', 'speaker'));
    const question = node('p', turn.question);
    if (draft?.status !== 'confirmed' || draft.turn_id < turn.turn_id) {
      const edit = button('编辑', () => editMessage(user, question, edit, turn, latestTurnId), 'edit-message');
      userHeader.append(edit);
    }
    user.append(userHeader, question);
    if (turn.reported_attempt) {
      user.append(node('p', `${turn.reported_attempt.step} · ${attemptLabel(turn.reported_attempt)}`, 'muted'));
    }
    const answer = node('article', undefined, 'bubble');
    const text = turn.backend === 'fake' && turn.evidence_ids.length
      ? '已找到检索候选。展开证据查看来源和原文摘录。' : turn.answer;
    const content = turn.backend === 'live' ? markdownContent(text) : node('p', text);
    const header = node('header', undefined, 'reply-header');
    header.append(node('p', 'IT 助手', 'speaker'));
    if (Number.isFinite(turn.elapsed_seconds)) {
      const elapsed = turn.elapsed_seconds < 0.1 ? '不到 0.1 秒' : `${turn.elapsed_seconds.toFixed(1)} 秒`;
      header.append(node('span', `耗时 ${elapsed}`, 'muted reply-time'));
    }
    answer.append(header, content);
    if (turn.decision_trace) answer.append(decisionDetails(turn));
    if (turn.evidence_ids.length) {
      const details = node('details');
      details.append(node('summary', `查看证据（${turn.evidence_ids.length}）`));
      const evidence = new Map((turn.evidence ?? []).map((item) => [item.evidence_id, item]));
      for (const id of turn.evidence_ids) {
        const item = evidence.get(id);
        const line = node('div', undefined, 'evidence-item');
        const source = typeof item?.source === 'string' ? item.source : id;
        line.append(node('p', source, 'muted evidence-source'));
        if (item?.excerpt) line.append(markdownContent(item.excerpt));
        details.append(line);
      }
      answer.append(details);
    }
    if (turn.turn_id === latestTurnId) {
      const actions = node('div', undefined, 'reply-actions');
      if (turn.feedback_kind === 'vpn_registration') {
        for (const [value, label] of Object.entries(registrationLabels)) {
          actions.append(button(label, () => send('还是不行', null, null, value)));
        }
      } else if (turn.feedback_kind === 'vpn_reconnect') {
        const { reconnect_step: step, recovered } = state.vpnDemo;
        actions.append(button('重连成功', () => send(recovered, step, 'succeeded')),
          button('重连仍失败', () => send('还是不行', step, 'failed')));
      } else {
        for (const step of turn.feedback_steps ?? []) {
          actions.append(button(`登记结果 · ${step.slice(0, 28)}${step.length > 28 ? '…' : ''}`, () => setFeedback(true, step.slice(0, 500))));
        }
      }
      if (actions.childElementCount) answer.append(actions);
    }
    messages.append(user, answer);
  }
  scrollToLatest();
}

function scrollToLatest() {
  const messages = byId('messages');
  messages.scrollTop = messages.scrollHeight;
}

function showPendingTurn(question, step, outcome, message) {
  const pending = byId('pending-turn');
  const hint = byId('slow-hint');
  const attempt = byId('pending-attempt');
  byId('pending-user').hidden = question === null;
  byId('pending-question').textContent = question ?? '';
  attempt.hidden = !step;
  attempt.textContent = step ? `${step} · ${outcomes[outcome]}` : '';
  byId('thinking-text').textContent = message;
  byId('send-label').textContent = '等待回复';
  byId('send-arrow').hidden = true;
  byId('wait-time').textContent = '0 秒';
  hint.hidden = true;
  pending.hidden = false;
  scrollToLatest();

  const started = performance.now();
  const timer = setInterval(() => {
    const seconds = Math.floor((performance.now() - started) / 1000);
    byId('wait-time').textContent = `${seconds} 秒`;
    hint.hidden = seconds < 20;
  }, 1000);
  return () => {
    clearInterval(timer);
    pending.hidden = true;
    byId('send-label').textContent = '发送';
    byId('send-arrow').hidden = false;
  };
}

function renderDetails() {
  const facts = Object.entries(state.task?.user_facts ?? {});
  const factList = node('dl', undefined, 'kv');
  for (const [name, values] of facts) {
    factList.append(node('dt', labels[name] ?? name), node('dd', values.join(' / ')));
  }
  byId('facts').replaceChildren(facts.length ? factList : node('p', '尚未记录环境信息', 'muted'));
  const attempts = state.task?.reported_attempts ?? [];
  const attemptList = node('ul', undefined, 'attempt-list');
  for (const attempt of attempts) attemptList.append(node('li', `${attempt.step} · ${attemptLabel(attempt)}`));
  byId('attempts').replaceChildren(attempts.length ? attemptList : node('p', '尚未登记操作', 'muted'));
  renderTicket();
}

function write(kind, data) {
  return act(kind === 'confirm' ? '正在提交已确认的工单…' : '正在恢复工单结果…', async () => {
    const id = state.task.task_id;
    try {
      await api(`${taskPath()}/${kind}`, data);
    } finally {
      await selectTask(id);
    }
  });
}

function ticketProgress(stage) {
  const list = node('ol', undefined, 'ticket-progress');
  const labels = [stage === 0 ? '草稿待确认' : '草稿', stage === 1 ? '结果待确认' : '授权提交', '已创建'];
  labels.forEach((label, index) => {
    const item = node('li', label);
    if (index <= stage) item.classList.add('reached');
    if (index === stage) item.setAttribute('aria-current', 'step');
    list.append(item);
  });
  return list;
}

let ticketView = 0;
const ticketDialog = byId('ticket-dialog');
ticketDialog.addEventListener('close', () => { ticketView += 1; });

async function showTickets(ticketId) {
  const view = ++ticketView;
  const content = byId('ticket-dialog-content');
  byId('ticket-dialog-title').textContent = ticketId ? '工单详情' : '我的工单';
  content.replaceChildren(node('p', '正在读取工单…', 'muted'));
  if (!ticketDialog.open) ticketDialog.showModal();
  try {
    if (ticketId) {
      const ticket = await api(`/tickets/${encodeURIComponent(ticketId)}`);
      if (!ticketDialog.open || view !== ticketView) return;
      const card = node('article', undefined, 'ticket-card');
      card.append(node('span', ticketStatuses[ticket.status] ?? ticket.status, 'ticket-badge'),
        node('h3', ticket.payload.title), node('p', ticket.ticket_id, 'ticket-number'),
        node('p', ticketCategories[ticket.payload.category] ?? ticket.payload.category, 'muted'),
        node('p', ticket.payload.description, 'ticket-copy'));
      const events = node('ol', undefined, 'ticket-events');
      const eventNames = { created: '已创建工单', comment: '补充了工单记录', transition: '更新了工单状态' };
      for (const event of ticket.events) {
        const item = node('li');
        item.append(node('strong', eventNames[event.kind] ?? '工单活动'),
          node('p', `${event.created_at} UTC`, 'muted'));
        events.append(item);
      }
      content.replaceChildren(button('返回工单列表', () => showTickets()), card, node('h3', '活动记录'), events);
    } else {
      const { tickets } = await api('/tickets');
      if (!ticketDialog.open || view !== ticketView) return;
      const list = node('ul', undefined, 'ticket-list');
      for (const ticket of tickets) {
        const item = node('li');
        const open = button(ticket.title, () => showTickets(ticket.ticket_id), 'ticket-list-item');
        open.append(node('span', ticketStatuses[ticket.status] ?? ticket.status, 'ticket-badge'),
          node('span', ticket.ticket_id, 'ticket-number'),
          node('span', ticketCategories[ticket.category] ?? ticket.category, 'muted'));
        item.append(open);
        list.append(item);
      }
      content.replaceChildren(tickets.length ? list : node('p', '还没有已创建的工单。', 'muted'));
    }
  } catch {
    if (ticketDialog.open && view === ticketView) {
      content.replaceChildren(node('p', '无法读取工单，请重试。'),
        button('重试', () => showTickets(ticketId)));
    }
  }
}

byId('open-tickets').addEventListener('click', () => showTickets());

function renderTicket() {
  const panel = byId('ticket');
  const action = state.task?.ticket_action;
  const draft = state.task?.ticket_draft;
  panel.replaceChildren();
  if (action?.state === 'succeeded' && action.result?.data?.ticket_id) {
    panel.append(ticketProgress(2));
    const card = node('div', undefined, 'ticket-card');
    card.append(node('p', '已创建工单', 'muted'), node('h3', action.result.data.payload?.title ?? '工单'),
      node('p', action.result.data.ticket_id, 'ticket-number'),
      button('查看工单详情', () => showTickets(action.result.data.ticket_id)));
    panel.append(card);
  } else if (action && action.state !== 'failed') {
    panel.append(ticketProgress(1));
    panel.append(node('p', '已授权，等待确认写入结果。', 'muted'), button('恢复结果', () => write('resume', {}), 'primary'));
  } else if (action?.state === 'failed') {
    panel.append(node('p', `提交失败 · ${action.result?.error_code ?? '未知错误'}`, 'muted'));
  } else if (draft?.status === 'awaiting_confirmation') {
    panel.append(ticketProgress(0));
    const card = node('div', undefined, 'ticket-card');
    card.append(node('p', '待确认草稿', 'muted'), node('h3', draft.payload.title), node('p', draft.payload.description, 'ticket-copy'));
    const details = node('details');
    details.append(node('summary', '核对提交字段'));
    const fields = node('dl', undefined, 'kv');
    for (const [label, value] of [
      ['分类', draft.payload.category], ['紧急度', draft.payload.urgency],
      ['设备编号', draft.payload.device_id ?? '未知'], ['尝试步骤', draft.payload.attempted_steps.join('\n') || '无'],
      ['证据编号', draft.payload.evidence_ids.join('\n') || '无'],
    ]) fields.append(node('dt', label), node('dd', value, 'ticket-copy'));
    details.append(fields);
    card.append(details);
    let fault;
    if (state.demoFaults) {
      const label = node('label', undefined, 'muted');
      fault = node('input');
      fault.type = 'checkbox';
      label.append(fault, ' 模拟提交后响应丢失');
      card.append(label);
    }
    card.append(button('确认并提交', () => write('confirm', {
      draft_id: draft.draft_id, simulate_lost_reply: fault?.checked ?? false,
    }), 'primary'));
    panel.append(card);
  } else {
    panel.append(node('p', draft?.status === 'superseded' ? '旧草稿已过期，可在对话中重新拟单。' : '暂无工单', 'muted'));
  }
}

function render() {
  const current = state.tasks.find((item) => item.task_id === state.task?.task_id);
  byId('task-title').textContent = current?.title ?? 'IT 支持';
  byId('task-id').textContent = state.task?.task_id ?? '';
  renderTasks();
  renderMessages();
  renderDetails();
}

async function createTask() {
  const task = await api('/tasks', {});
  await syncTasks();
  await selectTask(task.task_id);
}

function send(question, attemptedStep, outcome, registrationStatus) {
  const message = byId('mode').textContent === '离线检索' ? '正在检索资料' : '正在生成回复';
  return act(message, async () => {
    const input = byId('question');
    const draft = input.value;
    input.value = '';
    const hidePendingTurn = showPendingTurn(question, attemptedStep, outcome, message);
    try {
      if (!state.task) await createTask();
      await api(`${taskPath()}/ask`, { question, attempted_step: attemptedStep, outcome, registration_status: registrationStatus });
      clearComposer();
    } catch (error) {
      input.value = draft;
      throw error;
    } finally {
      hidePendingTurn();
    }
    status('正在加载本轮回复…');
    await syncTasks();
    await selectTask(state.task.task_id);
  });
}

function editMessage(user, question, edit, turn, latestTurnId) {
  if (state.busy) return;
  closeMessageEditor?.();
  const form = node('form', undefined, 'message-editor');
  const input = node('textarea');
  input.setAttribute('aria-label', '编辑问题');
  input.value = turn.question;
  input.maxLength = byId('question').maxLength;
  input.required = true;
  input.rows = 3;
  const controls = node('div', undefined, 'edit-actions');
  const submit = node('button', '保存并重新生成', 'primary');
  submit.type = 'submit';
  function close() {
    form.remove();
    question.hidden = false;
    edit.hidden = false;
    closeMessageEditor = null;
  }
  controls.append(button('取消', () => { close(); edit.focus(); }), submit);
  form.append(input);
  if (turn.turn_id !== latestTurnId) {
    form.append(node('p', '重新生成成功后，这条消息之后的对话将被移除。', 'muted'));
  }
  form.append(controls);
  form.addEventListener('submit', event => {
    event.preventDefault();
    const text = input.value.trim();
    if (text) regenerate(turn.turn_id, latestTurnId, text);
    else input.focus();
  });
  question.hidden = true;
  edit.hidden = true;
  user.append(form);
  closeMessageEditor = close;
  input.focus();
}

function regenerate(turnId, latestTurnId, question) {
  const message = '正在重新生成回复';
  return act(message, async () => {
    const hidePendingTurn = showPendingTurn(null, null, null, message);
    try {
      await api(`${taskPath()}/regenerate`, {
        turn_id: turnId, latest_turn_id: latestTurnId, question,
      });
      await syncTasks();
      await selectTask(state.task.task_id);
    } finally {
      hidePendingTurn();
    }
  });
}

byId('new-task').addEventListener('click', async () => {
  await act('正在新建任务…', async () => { await createTask(); clearComposer(); });
  byId('question').focus();
});
byId('ask-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const question = byId('question').value.trim();
  if (question) send(question, null, null);
});
byId('toggle-feedback').addEventListener('click', () => setFeedback(byId('feedback').hidden));
for (const outcome of ['failed', 'succeeded']) {
  byId(outcome).addEventListener('click', () => {
    const step = byId('attempted-step').value.trim();
    if (!step) { status('请填写实际尝试的操作。', true); byId('attempted-step').focus(); return; }
    const fallback = outcome === 'failed' || step === '已确认公司门户的自助恢复入口' ? '还是不行' : '这一步已完成。';
    send(byId('question').value.trim() || fallback, step, outcome);
  });
}

const taskStorageKey = () => `itagent-task-${state.user}`;

function setPasswordVisibility(toggle, visible) {
  byId(toggle.dataset.passwordToggle).type = visible ? 'text' : 'password';
  const label = visible ? '隐藏密码' : '显示密码';
  toggle.setAttribute('aria-label', label);
  toggle.title = label;
  toggle.classList.toggle('password-visible', visible);
}

for (const toggle of document.querySelectorAll('[data-password-toggle]')) {
  toggle.addEventListener('click', () => {
    setPasswordVisibility(toggle, byId(toggle.dataset.passwordToggle).type === 'password');
  });
  toggle.form.addEventListener('submit', () => setPasswordVisibility(toggle, false));
}

byId('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const password = byId('login-password');
  const submit = event.currentTarget.querySelector('button');
  submit.disabled = true;
  try {
    await api('/session/login', { user: byId('login-user').value, password: password.value });
    location.reload();
  } catch {
    byId('login-status').textContent = '登录失败，请检查账号和密码。';
    password.value = '';
    password.focus();
    submit.disabled = false;
  }
});
byId('logout').addEventListener('click', () => act('正在退出…', async () => {
  await api('/session/logout', {});
  location.reload();
}));

async function loadAccounts(focusUser) {
  const { accounts } = await api('/admin/accounts');
  let nextFocus;
  byId('account-list').replaceChildren(...accounts.map(({ user, active, admin }) => {
    const row = node('li');
    row.append(button(user, () => showAccountDetails(user), 'account-name-button'));
    if (admin) {
      row.append(node('span', '管理员', 'muted'));
    } else {
      const controls = node('div', undefined, 'account-controls');
      const toggle = button('', () => {
        manageAccounts(
          () => api('/admin/accounts/status', { user, active: !active }),
          active ? `已停用 ${user}。` : `已启用 ${user}。`,
          user,
        );
      }, 'account-switch');
      toggle.setAttribute('role', 'switch');
      toggle.setAttribute('aria-checked', String(active));
      toggle.setAttribute('aria-label', `启用账号 ${user}`);
      toggle.append(node('span', undefined, 'switch-track'));
      controls.append(node('span', active ? '已启用' : '已停用', 'muted'), toggle);
      row.append(controls);
      if (user === focusUser) nextFocus = toggle;
    }
    return row;
  }));
  nextFocus?.focus();
}

async function showAccountDetails(user) {
  const dialog = byId('account-detail');
  const heading = byId('account-detail-title');
  const content = byId('account-detail-content');
  const status = byId('account-detail-status');
  const list = byId('account-questions');
  const request = new AbortController();
  dialog.addEventListener('close', () => request.abort(), { once: true });
  heading.textContent = user;
  content.hidden = true;
  list.replaceChildren();
  status.textContent = '正在读取账号详情…';
  dialog.showModal();
  try {
    const details = await api(`/admin/accounts/${encodeURIComponent(user)}`);
    if (request.signal.aborted) return;
    status.textContent = details.admin ? '管理员' : details.active ? '已启用' : '已停用';
    const items = details.questions.map(({ question, created_at, task_id }) => {
      const item = node('li');
      item.append(node('p', question, 'account-question'), node('p', `${created_at} UTC · ${task_id}`, 'muted'));
      return item;
    });
    list.replaceChildren(...(items.length ? items : [node('li', '暂无提问记录。', 'muted')]));
    content.hidden = false;
  } catch {
    if (!request.signal.aborted) status.textContent = '无法读取账号详情，请重试。';
  }
}

async function manageAccounts(operation, success, focusUser) {
  if (state.busy) return;
  const message = byId('admin-status');
  await act('', async () => {
    try {
      await operation();
      message.textContent = success;
    } catch (error) {
      message.textContent = error.message === 'ACCOUNT_EXISTS'
        ? '账号已存在。' : error.message === 'RESERVED_ACCOUNT'
          ? '该账号由系统保留。' : '操作未完成，请检查输入后重试。';
      return;
    }
    try {
      await loadAccounts(focusUser);
    } catch {
      message.textContent = `${success}账号列表暂未刷新，请重新加载页面。`;
    }
  });
}

byId('account-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const input = byId('new-account-password');
  const data = { user: byId('new-account-user').value.trim(), password: input.value };
  input.value = '';
  manageAccounts(async () => {
    await api('/admin/accounts', data);
    form.reset();
  }, '账号已新增。');
});

act('正在载入任务…', async () => {
  const session = await api('/session');
  if (!session.user) {
    byId('login-panel').hidden = false;
    byId('mode').textContent = '待登录';
    byId('login-user').focus();
    return;
  }
  state.user = session.user;
  byId('account-name').textContent = session.login_enabled ? session.user : '';
  byId('logout').hidden = !session.login_enabled;
  if (session.admin) {
    byId('admin-panel').hidden = false;
    byId('mode').textContent = '账号管理';
    try {
      await loadAccounts();
    } catch {
      byId('admin-status').textContent = '无法读取账号列表，请刷新页面重试。';
    }
    return;
  }
  byId('workspace').hidden = false;
  const tasks = await syncTasks();
  const saved = localStorage.getItem(taskStorageKey());
  const selected = tasks.find((task) => task.task_id === saved) ?? tasks[0];
  if (selected) await selectTask(selected.task_id);
  else render();
});
