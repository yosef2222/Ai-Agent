'use strict';
const $ = id => document.getElementById(id);
const SVG_NS = 'http://www.w3.org/2000/svg';
const pages = {chat: ['Диалог', 'chat'], tasks: ['Мои задачи', 'tasks'], reminders: ['Напоминания', 'clock'], usage: ['Использование', 'chart']};
const statuses = {queued: 'В очереди', running: 'Выполняется', done: 'Готово', failed: 'Ошибка'};
const channelNames = {web: 'Веб-интерфейс', cli: 'CLI'};
let token = '';
try { token = sessionStorage.getItem('agent-token') || ''; } catch (_) { /* Storage is optional. */ }
$('token').value = token;
const chatDrafts = new Map();
let activeChat = 'default';
try { activeChat = localStorage.getItem('agent-active-chat') || 'default'; } catch (_) {}
let currentState = null, busy = false, filter = 'all', toastTimer, commandScope = 'navigation';
const snapshots = new Map();
function icon(name, extra = '') {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', 'icon' + (extra ? ' ' + extra : '')); svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG_NS, 'use'); use.setAttribute('href', '#i-' + name); svg.append(use); return svg;
}
function el(tag, className = '', text) {
  const node = document.createElement(tag); if (className) node.className = className;
  if (text !== undefined) node.textContent = text; return node;
}
function updateOnce(key, value, draw) {
  const signature = JSON.stringify(value);
  if (snapshots.get(key) !== signature) { draw(); snapshots.set(key, signature); }
}
function toast(text) { clearTimeout(toastTimer); $('toast').textContent = text; $('toast').hidden = false; toastTimer = setTimeout(() => { $('toast').hidden = true; }, 2500); }
function setError(text) { $('error').textContent = text; $('error').hidden = !text; }
async function api(path, data) {
  const response = await fetch(path, {method: data === undefined ? 'GET' : 'POST', headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token}, ...(data === undefined ? {} : {body: JSON.stringify(data)})});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || 'Не удалось выполнить запрос');
  return value;
}
function money(value, digits = 2) { return '$' + Number(value || 0).toFixed(digits); }
function number(value) { return Number(value || 0).toLocaleString('ru-RU'); }
function date(value, withTime = true) {
  const options = {timeZone: currentState?.timezone || 'Asia/Tomsk', day: 'numeric', month: 'short', ...(withTime ? {hour: '2-digit', minute: '2-digit'} : {})};
  return new Date(value * 1000).toLocaleString('ru-RU', options);
}
function emptyState(title, text, name = 'tasks', action = '') {
  const node = el('div', 'empty-state'); node.append(icon(name), el('h3', '', title), el('p', '', text));
  if (action) { const link = el('a', '', action); link.href = '#chat'; node.append(link); } return node;
}
function emptyConversation() {
  const node = el('div', 'empty-conversation');
  node.append(icon('spark'), el('h2', '', 'Чем помочь?'), el('p', '', 'Задайте вопрос или поручите задачу. Ассистент сохранит контекст диалога.'));
  return node;
}
/* Rendering is DOM-only: model output is never inserted as HTML. */
function inline(text) {
  const fragment = document.createDocumentFragment();
  const expression = /\*\*([^*\n]+)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let cursor = 0;
  for (const match of text.matchAll(expression)) {
    fragment.append(document.createTextNode(text.slice(cursor, match.index)));
    if (match[1]) fragment.append(el('strong', '', match[1]));
    else if (match[2]) fragment.append(el('code', '', match[2]));
    else { const link = el('a', '', match[3]); link.href = match[4]; link.target = '_blank'; link.rel = 'noopener noreferrer'; fragment.append(link); }
    cursor = match.index + match[0].length;
  }
  fragment.append(document.createTextNode(text.slice(cursor))); return fragment;
}
function markdown(text) {
  const fragment = document.createDocumentFragment();
  const lines = String(text).split('\n');
  let paragraph = [], list = null;
  const flush = () => { if (paragraph.length) { const p = el('p'); p.append(inline(paragraph.join('\n'))); fragment.append(p); paragraph = []; } list = null; };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith('```')) {
      flush(); const language = line.slice(3).trim() || 'код'; const contents = [];
      while (++i < lines.length && !lines[i].startsWith('```')) contents.push(lines[i]);
      const block = el('div', 'code-block'); const heading = el('div', 'code-heading', language);
      const copy = el('button', 'copy-button'); copy.type = 'button'; copy.append(icon('copy'), document.createTextNode('Копировать'));
      copy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(contents.join('\n')); toast('Код скопирован'); } catch (_) { toast('Не удалось скопировать. Выделите код вручную.'); } });
      heading.append(copy); const pre = el('pre'); pre.append(el('code', '', contents.join('\n'))); block.append(heading, pre); fragment.append(block); continue;
    }
    if (line.includes('|') && /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[i + 1] || '')) {
      flush();
      const cells = row => row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(value => value.trim());
      const titles = cells(line); const table = el('table'); const head = el('thead'); const heading = el('tr');
      for (const title of titles) { const cell = el('th'); cell.scope = 'col'; cell.append(inline(title)); heading.append(cell); }
      head.append(heading); table.append(head); const body = el('tbody'); i++;
      while (i + 1 < lines.length && lines[i + 1].trim().startsWith('|')) {
        const values = cells(lines[++i]); const row = el('tr');
        titles.forEach((_, index) => { const cell = el('td'); cell.append(inline(values[index] || '')); row.append(cell); });
        body.append(row);
      }
      table.append(body); const wrapper = el('div', 'table-wrap'); wrapper.append(table); fragment.append(wrapper); continue;
    }
    const heading = line.match(/^#{1,3}\s+(.+)/);
    if (heading) { flush(); const node = el('h3'); node.append(inline(heading[1])); fragment.append(node); continue; }
    const item = line.match(/^\s*(?:([-*])\s+|(\d+)\.\s+)(.+)/);
    if (item) {
      if (paragraph.length) flush(); const kind = item[1] ? 'ul' : 'ol';
      if (!list || list.tagName.toLowerCase() !== kind) { list = el(kind); if (kind === 'ol') list.start = Number(item[2]); fragment.append(list); }
      const node = el('li'); node.append(inline(item[3])); list.append(node); continue;
    }
    if (!line.trim()) flush(); else { list = null; paragraph.push(line); }
  }
  flush(); return fragment;
}
function demoResult(text) {
  const prefix = 'Демонстрационный результат инструмента:\n';
  if (!text.startsWith(prefix)) return null;
  try { return JSON.parse(text.slice(prefix.length)); } catch (_) { return null; }
}
function messageNode(message) {
  const node = el('article', 'message ' + message.role);
  node.setAttribute('aria-label', message.role === 'user' ? 'Ваше сообщение' : 'Ответ ассистента');
  const label = el('div', 'message-label'); const avatar = el('span', 'message-avatar');
  if (message.role === 'assistant') avatar.append(icon('spark')); else avatar.textContent = 'Вы';
  label.append(avatar, document.createTextNode(message.role === 'user' ? 'Вы' : 'Ассистент'));
  const content = el('div', 'message-content');
  const text = typeof message.content === 'string' ? message.content : JSON.stringify(message.content);
  const result = demoResult(text);
  if (result) {
    const details = el('details', 'tool-result'); const summary = el('summary');
    const isTree = typeof result.result === 'string' && result.result.includes('\n');
    summary.append(icon(result.ok ? (isTree ? 'folder' : 'check') : 'close'), el('span', '', result.ok ? (isTree ? 'Структура рабочей папки' : 'Инструмент выполнен') : 'Не удалось выполнить инструмент'), icon('chevron', 'tool-chevron'));
    const value = result.ok ? result.result : result.error;
    details.append(summary, el('pre', '', typeof value === 'string' ? value : JSON.stringify(value, null, 2)));
    if (isTree) details.open = true;
    content.append(details, el('div', 'demo-caption', 'Демонстрация · результат настоящего инструмента, без вызова LLM'));
  } else content.append(markdown(text));
  node.append(label, content);
  if (message.role === 'assistant') {
    const actions = el('div', 'message-actions'); const copy = el('button', 'icon-button');
    copy.type = 'button'; copy.setAttribute('aria-label', 'Копировать ответ'); copy.title = 'Копировать ответ'; copy.append(icon('copy'));
    copy.addEventListener('click', () => copyText(text, 'Ответ скопирован'));
    actions.append(copy); node.append(actions);
  }
  return node;
}
function toolActivity(call, response) {
  const name = call.function?.name || 'tool';
  const labels = {read_file: 'Прочитан файл', write_file: 'Файл записан', edit_file: 'Файл изменён',
    instructions: 'Инструкции прочитаны', list_tree: 'Структура каталога', shell: 'Команда выполнена',
    memory_save: 'Сохранено в памяти', memory_search: 'Поиск в памяти', web_search: 'Поиск в интернете',
    calendar_list: 'Календарь прочитан', calendar_remote_read: 'Личный календарь прочитан',
    calendar_external: 'Внешнее расписание прочитано', github: 'Репозиторий GitHub проверен',
    calendar_add: 'Событие создано', reminder_add: 'Напоминание создано',
    products_search: 'Предложения товаров проверены', home_devices: 'Устройства умного дома',
    history_tool_result: 'Прочитан сохранённый результат',
    home_control: 'Команда умного дома выполнена'};
  const success = response?.ok === true, failed = response?.ok === false;
  const node = el('details', 'tool-activity'); const summary = el('summary');
  summary.append(icon(response?.result?.confirmation_required ? 'clock' : failed ? 'close' : success ? 'check' : 'bolt'));
  summary.append(el('span', '', response?.result?.confirmation_required ? 'Ожидает подтверждения · ' + name : failed ? 'Ошибка инструмента · ' + name : success ? (labels[name] || name) : 'Вызов · ' + name));
  try { const args = JSON.parse(call.function.arguments); if (args.path) summary.append(el('code', 'tool-target', args.path)); } catch (_) { /* Invalid arguments remain visible in details. */ }
  summary.append(icon('chevron', 'tool-chevron'));
  const data = response ? JSON.stringify(response, null, 2) : 'Инструмент выполняется…';
  node.append(summary, el('pre', '', data));
  if (failed) node.classList.add('tool-failed');
  return node;
}
function renderApprovals(state) {
  updateOnce('approvals', state.approvals || [], () => {
    const nodes = (state.approvals || []).map(action => {
      const node = el('article', 'tool-activity');
      node.append(el('h3', '', 'Разрешить: ' + action.tool + '?'));
      node.append(el('pre', '', JSON.stringify({arguments: action.arguments, data: action.payload}, null, 2)));
      node.append(el('p', '', 'До подтверждения действие не выполняется. Разрешение действует 10 минут.'));
      for (const [label, accept] of [['Подтвердить', true], ['Отмена', false]]) {
        const button = el('button', 'primary-button', label); button.type = 'button';
        button.addEventListener('click', async () => {
          button.disabled = true;
          try { const result = await api('/api/approvals', {id: action.id, session: state.chat.id, accept}); toast(result.ok ? 'Обработано' : result.error); await refresh(); }
          catch (error) { setError(error.message); button.disabled = false; }
        });
        node.append(button);
      }
      return node;
    });
    $('action-approvals').replaceChildren(...nodes);
  });
}
function renderHistory(state) {
  updateOnce('history', state.history, () => {
    const scroller = $('chat-scroll'); const nearBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 100;
    const first = !snapshots.has('history');
    const responses = new Map();
    for (const message of state.history) {
      if (message.role === 'tool') {
        try { responses.set(message.tool_call_id, JSON.parse(message.content)); }
        catch (_) { responses.set(message.tool_call_id, {output: message.content}); }
      }
    }
    const nodes = [];
    for (const message of state.history) {
      if (['user', 'assistant'].includes(message.role) && message.content) nodes.push(messageNode(message));
      if (message.role === 'assistant') for (const call of message.tool_calls || []) nodes.push(toolActivity(call, responses.get(call.id)));
    }
    $('messages').replaceChildren(...(nodes.length ? nodes : [emptyConversation()]));
    if (!first && nearBottom) requestAnimationFrame(() => { scroller.scrollTop = scroller.scrollHeight; });
  });
  const active = state.tasks.filter(t => ['running', 'queued'].includes(t.status));
  updateOnce('pending', active.map(t => [t.id, t.status]), () => {
    if (!active.length) { $('pending-messages').replaceChildren(); return; }
    const node = el('div', 'pending-message'); const dots = el('span', 'thinking-dots'); dots.setAttribute('aria-hidden', 'true');
    dots.append(el('i'), el('i'), el('i')); node.append(dots, document.createTextNode(active.some(t => t.status === 'running') ? 'Ассистент работает над задачей…' : 'Задача в очереди…'));
    $('pending-messages').replaceChildren(node);
  });
}
function renderTasks(state) {
  const tasks = state.tasks;
  $('nav-task-count').textContent = tasks.length;
  $('rail-task-count').textContent = tasks.length;
  $('tasks-total').textContent = tasks.length;
  $('tasks-active').textContent = tasks.filter(t => ['queued', 'running'].includes(t.status)).length;
  $('tasks-done').textContent = tasks.filter(t => t.status === 'done').length;
  const filtered = tasks.filter(t => filter === 'all' || (filter === 'active' ? ['queued', 'running'].includes(t.status) : t.status === filter));
  $('task-list-count').textContent = filtered.length + ' в списке';
  updateOnce('tasks', [filter, tasks], () => {
    const nodes = filtered.map(task => {
      const node = el('details', 'task-item'); node.dataset.status = task.status;
      const summary = el('summary', 'task-summary'); const stateIcon = el('span', 'task-state-icon');
      stateIcon.append(icon(task.status === 'done' ? 'check' : task.status === 'failed' ? 'close' : 'clock'));
      const title = el('div', 'task-text'); title.append(el('strong', '', task.prompt), el('small', '', date(task.created) + ' · ' + (channelNames[task.channel] || (task.channel.startsWith('telegram:') ? 'Telegram' : task.channel))));
      const badge = el('span', 'status-badge' + (task.status === 'failed' ? ' failed' : ['queued', 'running'].includes(task.status) ? ' active' : ''), statuses[task.status] || task.status);
      summary.append(stateIcon, title, badge, icon('chevron'));
      node.append(summary, el('div', 'task-detail', task.result || (task.status === 'queued' ? 'Задача принята. Ассистент начнёт её по очереди.' : 'Результат появится после завершения.'))); return node;
    });
    $('task-list').replaceChildren(...(nodes.length ? nodes : [emptyState(filter === 'all' ? 'Первый шаг — одна задача' : 'Здесь пока пусто', filter === 'all' ? 'Поручите что-нибудь ассистенту. Ход работы и результат появятся здесь.' : 'Задач с таким статусом пока нет.', 'tasks', 'Открыть диалог ↗')]));
  });
  updateOnce('recent-tasks', tasks.slice(0, 3), () => {
    const nodes = tasks.slice(0, 3).map(task => {
      const node = el('a', 'recent-item' + (task.status === 'failed' ? ' failed' : ['queued', 'running'].includes(task.status) ? ' active' : '')); node.href = '#tasks';
      node.append(el('p', '', task.prompt), el('small', '', (statuses[task.status] || task.status) + ' · ' + date(task.created, false))); return node;
    });
    $('recent-tasks').replaceChildren(...(nodes.length ? nodes : [el('p', 'rail-empty', 'Пока нет задач. Начните с того, что хочется сделать сегодня.')]));
  });
}
function renderReminders(state) {
  const reminders = state.reminders.filter(r => r.active).sort((a, b) => a.due - b.due);
  $('nav-reminder-count').textContent = reminders.length; $('reminders-count').textContent = reminders.length;
  updateOnce('reminders', reminders, () => {
    const nodes = reminders.map(reminder => {
      const node = el('div', 'reminder-item'); const stamp = el('div', 'reminder-date'); stamp.append(icon('calendar'), document.createTextNode(date(reminder.due)));
      node.append(stamp, el('p', '', reminder.text), el('small', '', reminder.interval ? 'Повторяется каждые ' + Math.round(reminder.interval / 60) + ' мин.' : 'Однократное напоминание')); return node;
    });
    $('reminder-list').replaceChildren(...(nodes.length ? nodes : [emptyState('Ничего не забыто', 'Попросите ассистента напомнить о встрече или задаче в нужное время.', 'clock', 'Создать в диалоге ↗')]));
    $('recent-reminders').replaceChildren(...(reminders.length ? reminders.slice(0, 2).map(r => { const node = el('a', 'recent-item active'); node.href = '#reminders'; node.append(el('p', '', r.text), el('small', '', date(r.due))); return node; }) : [el('p', 'rail-empty', 'Всё спокойно. Запланированных напоминаний пока нет.')]));
  });
  updateOnce('notifications', state.notifications, () => {
    const nodes = state.notifications.map(note => { const node = el('div', 'notification-item', note.text); node.append(el('small', '', date(note.created))); return node; });
    $('notifications').replaceChildren(...(nodes.length ? nodes : [emptyState('Вы всё прочитали', 'Когда наступит время напоминания, уведомление появится здесь.', 'chat')]));
  });
}
function renderUsage(state) {
  const totals = state.totals || state.usage.reduce((a, r) => ({input_tokens: a.input_tokens + r.input_tokens, output_tokens: a.output_tokens + r.output_tokens, calls: a.calls + 1}), {input_tokens: 0, output_tokens: 0, calls: 0});
  const percent = state.budget > 0 ? state.spend / state.budget * 100 : 0;
  $('spend').textContent = money(state.spend, 4); $('sidebar-spend').textContent = money(state.spend);
  $('budget-spend').textContent = money(state.spend, 4); $('remaining').textContent = money(Math.max(0, state.budget - state.spend));
  for (const id of ['budget', 'budget-total', 'sidebar-budget']) $(id).textContent = money(state.budget);
  for (const id of ['budget-bar', 'sidebar-progress']) $(id).value = Math.max(0, Math.min(100, percent));
  $('budget-percent').textContent = (percent > 0 && percent < 1 ? '<1' : Math.round(percent)) + '%';
  $('call-count').textContent = number(totals.calls);
  $('input-tokens').textContent = number(totals.input_tokens); $('output-tokens').textContent = number(totals.output_tokens);
  $('usage-mode').textContent = state.demo ? 'Деморежим · без платных вызовов' : 'Включая сокращение контекста';
  const total = totals.input_tokens + totals.output_tokens;
  $('input-share').style.width = (total ? totals.input_tokens / total * 100 : 0) + '%';
  $('output-share').style.width = (total ? totals.output_tokens / total * 100 : 0) + '%';
  updateOnce('usage', state.usage.slice(0, 20), () => {
    const nodes = state.usage.slice(0, 20).map(call => {
      const row = el('div', 'usage-item'); const title = el('div');
      const purpose = call.purpose.startsWith('compaction') ? 'Сокращение контекста' : call.purpose === 'readiness' ? 'Проверка подключения' : 'Запрос к модели';
      title.append(el('strong', '', purpose), el('small', '', date(call.created) + ' · ' + call.model));
      row.append(title, el('span', '', number(call.input_tokens) + ' / ' + number(call.output_tokens)), el('span', '', money(call.cost, 4))); return row;
    });
    $('usage-list').replaceChildren(...(nodes.length ? nodes : [emptyState('Пока без расходов', 'После первого запроса здесь появятся использованные токены и стоимость.', 'chart')]));
  });
}
function renderChats(state) {
  updateOnce('chat-list', [activeChat, state.chats], () => {
    const nodes = state.chats.map(chat => {
      const button = el('button', 'chat-list-item'); button.type = 'button';
      button.setAttribute('aria-current', String(chat.id === activeChat));
      button.append(icon('chat'), el('span', '', chat.title));
      button.addEventListener('click', () => selectChat(chat.id)); return button;
    });
    $('chat-list').replaceChildren(...nodes);
  });
}
async function selectChat(id) {
  chatDrafts.set(activeChat, $('prompt').value);
  $('prompt').value = chatDrafts.get(id) || ''; autosize();
  activeChat = id; currentState = null; snapshots.clear();
  try { localStorage.setItem('agent-active-chat', id); } catch (_) {}
  $('messages').replaceChildren(el('p', 'field-hint', 'Открываем чат…')); $('pending-messages').replaceChildren();
  location.hash = 'chat'; route(); closeSidebar(); await refresh();
}
$('new-chat').addEventListener('click', async () => {
  $('new-chat').disabled = true;
  try { const chat = await api('/api/chats', {title: 'Новый чат', model_id: currentState?.chat.model_id || 'default'}); await selectChat(chat.id); $('prompt').focus(); }
  catch (error) { setError(error.message); } finally { $('new-chat').disabled = false; }
});
function renderModels(state) {
  updateOnce('model-select', [state.models, state.chat.model_id], () => {
    const options = state.models.map(model => { const option = el('option', '', model.label); option.value = model.id; return option; });
    $('chat-model-select').replaceChildren(...options); $('chat-model-select').value = state.chat.model_id;
  });
  updateOnce('model-list', state.models, () => {
    const nodes = state.models.map(model => {
      const row = el('div', 'model-item'), title = el('div', 'model-item-title'), actions = el('div', 'model-item-actions');
      title.append(el('strong', '', model.label), el('small', '', (model.upstream_model || model.gateway_model) + ' · $' + model.input_price + ' / $' + model.output_price + ' за 1 млн'));
      for (const [label, action] of [['Проверить', 'test'], ...(!model.builtin ? [['Удалить', 'delete']] : [])]) {
        const button = el('button', '', label); button.type = 'button';
        button.addEventListener('click', async () => {
          button.disabled = true; $('model-operation-status').textContent = action === 'test' ? 'Проверяем соединение и вызов инструмента…' : 'Удаляем модель…';
          try { const result = await api('/api/models/' + model.id + '/' + action, {}); $('model-operation-status').textContent = result.message || 'Модель удалена'; await refresh(); }
          catch (error) { $('model-operation-status').textContent = error.message; }
          finally { button.disabled = false; }
        }); actions.append(button);
      }
      row.append(title, actions); return row;
    }); $('model-list').replaceChildren(...nodes);
  });
}
$('chat-model-select').addEventListener('change', async () => {
  try { await api('/api/chats/' + activeChat, {model_id: $('chat-model-select').value}); await refresh(); toast('Модель выбрана для новых сообщений'); }
  catch (error) { setError(error.message); }
});
$('manage-models').addEventListener('click', async () => {
  $('model-operation-status').textContent = ''; $('models-dialog').showModal();
  try { const result = await api('/api/models/available'); $('gateway-model-options').replaceChildren(...result.models.map(name => { const option = el('option'); option.value = name; return option; })); }
  catch (error) { $('model-operation-status').textContent = error.message; }
});
function modelKindChanged() {
  const upstream = $('model-kind').value === 'upstream'; $('upstream-fields').hidden = !upstream;
  $('model-base').required = upstream; $('model-api-key').required = upstream;
  $('model-id').placeholder = upstream ? 'openai/ID-модели' : 'Имя из списка шлюза';
}
$('model-kind').addEventListener('change', modelKindChanged); modelKindChanged();
$('model-form').addEventListener('submit', async event => {
  event.preventDefault(); $('save-model').disabled = true; $('model-form-error').hidden = true;
  const data = {label: $('model-label').value.trim(), kind: $('model-kind').value, model: $('model-id').value.trim(),
    input_price: Number($('model-input-price').value), output_price: Number($('model-output-price').value),
    context_tokens: Number($('model-context').value), output_tokens: Number($('model-output-limit').value)};
  if (data.kind === 'upstream') { data.api_base = $('model-base').value.trim(); data.api_key = $('model-api-key').value.trim(); }
  try {
    const profile = await api('/api/models', data); $('model-api-key').value = ''; delete data.api_key;
    await api('/api/chats/' + activeChat, {model_id: profile.id}); snapshots.delete('model-list'); await refresh();
    $('model-form').reset(); modelKindChanged(); $('add-model-details').open = false;
    $('model-operation-status').textContent = 'Модель добавлена и выбрана для текущего чата. Нажмите «Проверить» для теста подключения.';
  } catch (error) { $('model-form-error').textContent = error.message; $('model-form-error').hidden = false; }
  finally { delete data.api_key; $('save-model').disabled = false; }
});
$('models-dialog').addEventListener('close', () => { $('model-api-key').value = ''; });
async function refresh() {
  if (busy) return; busy = true; const refreshingChat = activeChat;
  try {
    const requestedChat = activeChat;
    const state = await api('/api/state?session=' + encodeURIComponent(requestedChat));
    if (requestedChat !== activeChat) return;
    currentState = state; setError(''); renderChats(state); renderModels(state);
    $('chat-title').textContent = state.chat.title;
    if (document.activeElement !== $('conversation-name')) $('conversation-name').value = state.chat.title;
    $('chat-session-id').textContent = state.chat.id === 'default' ? 'Общий чат' : 'Отдельный чат';
    $('send-status').textContent = state.chat.id === 'default' ? 'Общий чат · Telegram и CLI' : 'Отдельные история и память';
    $('mode').className = 'connection-pill' + (state.demo ? ' demo' : '');
    $('mode').replaceChildren(el('span', 'status-dot'), document.createTextNode(state.demo ? 'Деморежим' : 'Сервер доступен'));
    $('connection-label').textContent = 'Сервер доступен';
    const rawModel = state.model_label || state.model;
    const modelName = rawModel === 'deepseek/deepseek-flash' ? 'DeepSeek Flash' : rawModel;
    $('model').textContent = state.demo ? 'Ассистент' : modelName;
    $('model-mode').textContent = state.demo ? 'без LLM' : 'через шлюз';
    $('chat-model-label').textContent = state.demo ? 'Деморежим · без LLM' : modelName;
    $('settings-model').textContent = state.demo ? 'Деморежим' : modelName;
    $('settings-model-hint').textContent = state.demo ? 'Инструменты работают. Для ответов модели подключите LLM-шлюз.' : 'Выбранная модель применяется к новым сообщениям этого чата.';
    $('footer-status').textContent = state.demo ? 'Демонстрация · локальное пространство' : 'Сервер доступен · контекст сохраняется';
    $('zone').textContent = state.timezone;
    renderApprovals(state); renderHistory(state); renderTasks(state); renderReminders(state); renderUsage(state);
  } catch (error) {
    if (error.message === 'Чат не найден' && activeChat !== 'default') { activeChat = 'default'; try { localStorage.setItem('agent-active-chat', activeChat); } catch (_) {} setTimeout(refresh, 0); }
    setError(error.message === 'Failed to fetch' ? 'Нет связи с сервером. Проверьте, запущен ли ассистент. Мы попробуем подключиться снова.' : error.message);
    $('mode').className = 'connection-pill offline'; $('mode').replaceChildren(el('span', 'status-dot'), document.createTextNode('Нет подключения'));
    $('connection-label').textContent = 'Нет подключения';
    $('footer-status').textContent = 'Нет подключения к серверу';
  } finally { busy = false; if (refreshingChat !== activeChat) queueMicrotask(refresh); }
}
function closeSidebar() { $('sidebar').classList.remove('is-open'); $('close-sidebar').hidden = true; $('open-sidebar').setAttribute('aria-expanded', 'false'); }
function route() {
  let page = location.hash.slice(1) || 'chat'; if (!pages[page]) page = 'chat';
  for (const name of Object.keys(pages)) $(name).hidden = page !== name;
  document.querySelectorAll('[data-page]').forEach(link => { if (link.dataset.page === page) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); });
  $('page-label').textContent = pages[page][0]; document.title = pages[page][0] + ' — Ассистент'; closeSidebar();
  $('toggle-chat-settings').hidden = page !== 'chat';
  $('suggestions').hidden = true;
  $('toggle-suggestions').setAttribute('aria-expanded', 'false');
}
function fillPrompt(text) { location.hash = 'chat'; route(); $('prompt').value = text; autosize(); $('prompt').focus(); }
function autosize() { $('prompt').style.height = 'auto'; $('prompt').style.height = Math.min(160, Math.max(31, $('prompt').scrollHeight)) + 'px'; }
document.querySelectorAll('[data-prompt]').forEach(button => button.addEventListener('click', () => fillPrompt(button.dataset.prompt)));
document.querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
  filter = button.dataset.filter;
  document.querySelectorAll('[data-filter]').forEach(b => { b.classList.toggle('active', b === button); b.setAttribute('aria-pressed', b === button ? 'true' : 'false'); });
  if (currentState) renderTasks(currentState);
}));
$('compose').addEventListener('submit', async event => {
  event.preventDefault(); const text = $('prompt').value.trim(); if (!text) return; const sendingChat = activeChat;
  $('send').disabled = true;
  try {
    await api('/api/tasks', {prompt: text, session: sendingChat});
    chatDrafts.delete(sendingChat);
    if (activeChat === sendingChat) { $('prompt').value = ''; autosize(); $('send-status').textContent = 'Принято в очередь. Можно продолжать.'; }
    toast('Задача принята'); await refresh();
    requestAnimationFrame(() => { $('chat-scroll').scrollTop = $('chat-scroll').scrollHeight; });
  } catch (error) { setError(error.message); } finally { $('send').disabled = false; $('prompt').focus(); }
});
$('prompt').addEventListener('input', autosize);
$('prompt').addEventListener('keydown', event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (!$('send').disabled) $('compose').requestSubmit(); } });
$('open-settings').addEventListener('click', () => $('settings-dialog').showModal());
$('settings-form').addEventListener('submit', async event => {
  event.preventDefault(); token = $('token').value;
  try { sessionStorage.setItem('agent-token', token); } catch (_) { /* A session still works without storage. */ }
  $('settings-dialog').close(); await refresh();
});
document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => $(button.dataset.close).close()));
function commandResults() {
  const query = $('command-query').value.toLocaleLowerCase('ru');
  if (commandScope === 'chat') {
    const actions = [
      ['Настройки диалога', 'settings', () => { $('search-dialog').close(); setChatSettings(true); }],
      ['Изменить название', 'chat', () => { $('search-dialog').close(); setChatSettings(true); $('conversation-name').focus(); }],
      ['Копировать диалог', 'copy', () => {
        $('search-dialog').close();
        const text = (currentState?.history || []).filter(m => ['user', 'assistant'].includes(m.role) && m.content).map(m => (m.role === 'user' ? 'Вы' : 'Ассистент') + ':\n' + m.content).join('\n\n');
        if (text) copyText(text, 'Диалог скопирован'); else toast('В диалоге пока нет сообщений');
      }]
    ].filter(([label]) => label.toLocaleLowerCase('ru').includes(query));
    $('command-results').replaceChildren(...(actions.length ? actions.map(([label, name, action]) => {
      const button = el('button', 'command-result'); button.type = 'button'; button.append(icon(name), el('span', '', label), el('span', '', '↵')); button.addEventListener('click', action); return button;
    }) : [el('div', 'empty-state', 'Действие не найдено')]));
    return;
  }
  const results = Object.entries(pages).filter(([, value]) => value[0].toLocaleLowerCase('ru').includes(query));
  $('command-results').replaceChildren(...(results.length ? results.map(([page, [label, name]]) => {
    const link = el('a', 'command-result'); link.href = '#' + page; link.append(icon(name), el('span', '', label), el('span', '', '↵')); link.addEventListener('click', () => $('search-dialog').close()); return link;
  }) : [el('div', 'empty-state', 'Раздел не найден')]));
}
function openSearch(scope = 'navigation') {
  if ($('search-dialog').open) { $('search-dialog').close(); return; }
  commandScope = scope; $('command-query').value = '';
  $('command-query').placeholder = scope === 'chat' ? 'Действия с диалогом…' : 'Перейти к разделу…';
  commandResults(); $('search-dialog').showModal(); $('command-query').focus();
}
$('open-search').addEventListener('click', () => openSearch()); $('command-query').addEventListener('input', commandResults);
$('command-query').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); $('command-results').querySelector('a,button')?.click(); } });
document.addEventListener('keydown', event => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); openSearch(); }
  if (event.key === 'Escape') { closeSidebar(); setChatSettings(false); $('suggestions').hidden = true; $('toggle-suggestions').setAttribute('aria-expanded', 'false'); }
});
$('open-sidebar').addEventListener('click', () => { const open = !$('sidebar').classList.contains('is-open'); $('sidebar').classList.toggle('is-open', open); $('close-sidebar').hidden = !open; $('open-sidebar').setAttribute('aria-expanded', String(open)); });
$('close-sidebar').addEventListener('click', closeSidebar);
function setTheme(theme) {
  document.documentElement.dataset.theme = theme; const dark = theme === 'dark';
  $('theme-icon').setAttribute('href', dark ? '#i-sun' : '#i-moon');
  $('theme-toggle').setAttribute('aria-label', dark ? 'Включить светлую тему' : 'Включить тёмную тему');
  try { localStorage.setItem('agent-theme', theme); } catch (_) { /* Optional preference storage. */ }
}
let initialTheme = 'dark'; try { initialTheme = localStorage.getItem('agent-theme') || 'dark'; } catch (_) { /* Default dark. */ }
setTheme(initialTheme === 'light' ? 'light' : 'dark');
$('theme-toggle').addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
async function copyText(text, success) {
  try { await navigator.clipboard.writeText(text); toast(success); }
  catch (_) { toast('Не удалось скопировать. Выделите текст вручную.'); }
}
function setChatSettings(open) {
  $('chat-settings').hidden = !open; $('chat').classList.toggle('settings-open', open);
  $('toggle-chat-settings').setAttribute('aria-expanded', String(open));
  $('toggle-chat-settings').setAttribute('aria-label', open ? 'Закрыть настройки диалога' : 'Открыть настройки диалога');
}
$('toggle-chat-settings').addEventListener('click', () => setChatSettings($('chat-settings').hidden));
$('close-chat-settings').addEventListener('click', () => setChatSettings(false));
$('open-model-settings').addEventListener('click', () => setChatSettings($('chat-settings').hidden));
$('toggle-suggestions').addEventListener('click', () => {
  const open = $('suggestions').hidden; $('suggestions').hidden = !open;
  $('toggle-suggestions').setAttribute('aria-expanded', String(open));
});
$('chat-actions').addEventListener('click', () => openSearch('chat'));
$('open-commands').addEventListener('click', () => openSearch());
async function saveChatTitle() {
  const session = activeChat, title = $('conversation-name').value;
  try { await api('/api/chats/' + session, {title}); await refresh(); toast('Название сохранено'); }
  catch (error) { setError(error.message); }
}
$('save-chat-title').addEventListener('click', saveChatTitle);
$('conversation-name').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); saveChatTitle(); } });
function compactChat(value) {
  $('chat').classList.toggle('compact-chat', value); $('compact-chat').checked = value;
  try { localStorage.setItem('agent-compact-chat', String(value)); } catch (_) { /* Optional preference. */ }
}
$('compact-chat').addEventListener('change', () => compactChat($('compact-chat').checked));
try { compactChat(localStorage.getItem('agent-compact-chat') === 'true'); } catch (_) { /* Default density. */ }
window.addEventListener('hashchange', route); route(); refresh(); setInterval(refresh, 2000);
