<script setup>
import { computed, nextTick, reactive, ref, watch } from 'vue';

const props = defineProps({ api: Function, go: Function, path: String, account: Object });
const approvedAdmin = computed(() => props.account?.rank === 'admin');
const statuses = { draft: '草稿', leaders: '待 leader 评审', teacher: '待老师', revision: '待补充', approved: '已批准', rejected: '已拒绝', withdrawn: '已撤回', expired: '已关闭' };
const projectStatuses = { draft: '草稿', active: '进行中', paused: '暂停', closed: '已结题', archived: '已归档' };
const tiers = { 1: '小额', 2: '中额', 3: '大额' };
const kinds = { issued: '整笔发放', reversed: '冲正发放', released: '撤销未发额度', consumption: '登记累计消耗' };
const voting = { approve: '通过', adjust: '建议调整', reject: '非常不合理' };
const decisions = { approve: '批准', revision: '退回补充', reject: '拒绝', freeze: '冻结', unfreeze: '解冻' };
const legacyFields = [['problem', '问题'], ['experiment', '实验方案'], ['api_use', 'API 用途'], ['platform', '平台'], ['model', '模型'], ['quantity', '调用量'], ['unit_price', '单价依据'], ['estimate', '估算说明'], ['outcome', '预期产出'], ['expected_date', '预计完成'], ['previous_progress', '前轮进度'], ['remaining', '已用及剩余'], ['additional_reason', '追加原因']];
const lists = ref(null);
const record = ref(null);
const inbox = ref(null);
const settings = ref(null);
const roster = ref([]);
const preview = ref(null);
const loading = ref(false);
const busy = ref(false);
const error = ref('');
const notice = ref('');
const view = ref('projects');
const editing = ref('');
const filterDefaults = () => ({ q: '', status: '', mine: false, start: '', end: '', page: 1 });
const filters = reactive(filterDefaults());
const projectDefault = () => ({ name: '', note: '', status: 'active', participant_ids: [] });
const proposalDefault = () => ({ amountText: '', start_date: '', end_date: '', note: '', participant_ids: [] });
const project = reactive(projectDefault());
const proposal = reactive(proposalDefault());
const post = reactive({ kind: 'comment', body: '', parent_id: null });
const vote = reactive({ decision: 'approve', amountText: '', reason: '' });
const ruling = reactive({ decision: 'approve', amountText: '', reason: '', public_note: '' });
const ledger = reactive({ kind: 'issued', amountText: '', platform: '', reference: '', reason: '', reverses_id: '' });
const leader = reactive({ member_id: '', leader_id: '', reason: '', reroute: false });
const transfer = reactive({ owner_id: '', reason: '' });
const email = ref('');
let refreshSequence = 0;
const moneyFields = [['small','小额上限'],['medium','中额上限'],['budget','总预算']];
const settingsForm = reactive({});
const participantChoice = ref('');
const formHeading = ref(null);
const currentForm = computed(() => editing.value === 'project' ? project : proposal);
const participantOptions = computed(() => {
  const candidates = editing.value === 'project' ? roster.value : record.value?.project.participants || [];
  return candidates.filter((person) => person.id !== (record.value?.project.owner_id ?? props.account.id));
});
const openForm = async (name) => {
  participantChoice.value = '';
  editing.value = name;
  await nextTick();
  formHeading.value?.focus();
};
const addParticipant = () => {
  if (participantChoice.value !== '' && !currentForm.value.participant_ids.includes(participantChoice.value)) {
    currentForm.value.participant_ids.push(participantChoice.value);
  }
  participantChoice.value = '';
};
const removeParticipant = (id) => {
  currentForm.value.participant_ids = currentForm.value.participant_ids.filter((memberId) => memberId !== id);
};
const participantName = (id) => participantOptions.value.find((person) => person.id === id)?.name || '历史参与人';
const segment = computed(() => props.path.split('/')[2] || '');
const id = computed(() => Number(props.path.split('/')[3]) || null);
const canSubmitForm = computed(() => record.value?.project.status === 'active' &&
  (segment.value === 'requests' ? record.value.request.can_submit : record.value.project.editable));
const decisionOptions = computed(() => {
  const item = record.value?.request;
  if (!item || !['leaders', 'teacher', 'revision', 'approved'].includes(item.status)) return [];
  if (item.frozen) return ['unfreeze'];
  return item.status === 'approved' ? ['freeze'] : ['approve', 'revision', 'reject', 'freeze'];
});
watch(decisionOptions, (options) => {
  if (!options.includes(ruling.decision)) ruling.decision = options[0] || 'approve';
}, { flush: 'sync' });
const reversible = computed(() => {
  const entries = record.value?.request?.ledger_entries || [];
  const reversed = new Set(entries.filter((entry) => entry.kind === 'reversed').map((entry) => entry.reverses_id));
  return entries.filter((entry) => entry.kind === 'issued' && !reversed.has(entry.id));
});
const ledgerOptions = computed(() => {
  const item = record.value?.request;
  if (item?.status !== 'approved') return [];
  return [
    ...(!item.frozen && item.pending_issue > 0 ? ['issued', 'released'] : []),
    ...(item.issued > 0 || item.consumption != null ? ['consumption'] : []),
    ...(reversible.value.length ? ['reversed'] : []),
  ];
});
watch(ledgerOptions, (options) => {
  if (!options.includes(ledger.kind)) ledger.kind = options[0] || 'issued';
}, { flush: 'sync' });
const period = (value) => [value.start_date, value.end_date].filter(Boolean).join(' 至 ') || '—';
const date = (stamp) => stamp ? new Date(stamp * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '—';
const amount = (value, currency) => value == null ? '未知 / 待登记' : new Intl.NumberFormat('zh-CN', { style: 'currency', currency }).format(value / 100);
const decimal = (value) => value == null ? '' : (value / 100).toFixed(2);
const url = (value) => /^https?:\/\//i.test(value || '') ? value : undefined;
const cost = (raw) => {
  const value = String(raw).trim();
  if (!/^\d{1,11}(\.\d{1,2})?$/.test(value)) throw new Error('金额只能填非负金额，最多两位小数。');
  const [whole, fraction = ''] = value.split('.');
  const result = Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
  if (result > 1_000_000_000_000) throw new Error('金额超出系统上限。');
  return result;
};
const optionalMoney = (value) => value === '' || value == null ? null : cost(value);
const action = async (fn) => {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  notice.value = '';
  try { await fn(); }
  catch (problem) { error.value = problem.message; }
  finally { busy.value = false; }
};

function searchParams() {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries({
    q: filters.q, status: filters.status,
    mine: filters.mine ? '1' : '', start: filters.start, end: filters.end, page: filters.page,
  })) if (value !== '') query.set(key, value);
  return query;
}

function fromUrl() {
  const query = new URLSearchParams(location.search);
  view.value = query.get('view') === 'requests' ? 'requests' : 'projects';
  Object.assign(filters, {
    q: query.get('q') || '', status: query.get('status') || '', mine: query.get('mine') === '1',
    start: query.get('start') || '', end: query.get('end') || '', page: Number(query.get('page') || 1),
  });
}

async function refresh(reset = false) {
  const sequence = ++refreshSequence;
  loading.value = true;
  if (reset) {
    editing.value = '';
    preview.value = null;
    error.value = '';
    notice.value = '';
    record.value = null;
  }
  try {
    if (segment.value === 'projects' && id.value) {
      const project = await props.api('/funding/projects/' + id.value);
      if (sequence !== refreshSequence) return;
      record.value = project;
      if (approvedAdmin.value) {
        const people = await props.api('/funding/people');
        if (sequence === refreshSequence) roster.value = people;
      }
    }
    else if (segment.value === 'requests' && id.value) {
      const request = await props.api('/funding/requests/' + id.value);
      if (sequence === refreshSequence) record.value = request;
    }
    else if (segment.value === 'tasks') {
      const tasks = await props.api('/funding/tasks');
      if (sequence !== refreshSequence) return;
      inbox.value = tasks;
      email.value = tasks.email;
    } else if (segment.value === 'settings') {
      const [adminSettings, people] = await Promise.all([props.api('/funding/admin'), props.api('/funding/people')]);
      if (sequence !== refreshSequence) return;
      settings.value = adminSettings;
      roster.value = people;
      const source = adminSettings.rules || {};
      for (const [key] of moneyFields) settingsForm[key + 'Text'] = decimal(source[key]);
    } else {
      if (reset) fromUrl();
      const overview = await props.api('/funding?' + searchParams());
      if (sequence === refreshSequence) lists.value = overview;
    }
  } catch (problem) {
    if (sequence === refreshSequence) error.value = problem.message;
  } finally {
    if (sequence === refreshSequence) loading.value = false;
  }
}

watch(() => props.path, () => refresh(true), { immediate: true });
const goTo = (destination) => props.go(destination);
const selectView = (name) => {
  if (view.value === name || busy.value) return;
  view.value = name;
  if (name === 'projects') Object.assign(filters, { status: '', start: '', end: '' });
  return applyFilters();
};
const applyFilters = (page = 1) => action(async () => {
  filters.page = page;
  const query = searchParams();
  if (view.value === 'requests') query.set('view', 'requests');
  history.replaceState(null, '', '/funding?' + query);
  await refresh();
});
const clearFilters = () => {
  Object.assign(filters, filterDefaults());
  return applyFilters();
};
const startProject = (existing = null) => action(async () => {
  roster.value = await props.api('/funding/people');
  Object.assign(project, projectDefault(), existing ? { name: existing.name, note: existing.note || '', status: existing.status,
    participant_ids: existing.participants.map((person) => person.id) } : {});
  const lookup = new Map([...roster.value, ...(existing?.participants || [])].map((person) => [person.id, person]));
  roster.value = [...lookup.values()];
  await openForm('project');
});
const saveProject = () => action(async () => {
  const existing = segment.value === 'projects' && id.value;
  const result = await props.api('/funding/projects' + (existing ? '/' + id.value : ''), existing ? 'PUT' : 'POST', project);
  editing.value = '';
  if (existing) await refresh();
  else await goTo('/funding/projects/' + result.id);
});
const transferProject = () => action(async () => {
  const result = await props.api('/funding/projects/' + id.value + '/owner', 'PUT', transfer);
  Object.assign(transfer, { owner_id: '', reason: '' });
  notice.value = result.message;
  await refresh();
});
const startProposal = (existing = null) => {
  Object.assign(proposal, proposalDefault(), existing || {},
    { amountText: decimal(existing?.amount), start_date: existing?.start_date || '', end_date: existing?.end_date || '',
      participant_ids: [...(existing?.participant_ids || [])] });
  return openForm('proposal');
};
const saveProposal = (submitNow = false) => action(async () => {
  const total = cost(proposal.amountText);
  if (!total) throw new Error('请输入大于零的申请金额。');
  if (proposal.end_date < proposal.start_date) throw new Error('结束日期不能早于开始日期。');
  const payload = { amount: total, start_date: proposal.start_date, end_date: proposal.end_date, note: proposal.note, participant_ids: proposal.participant_ids };
  const existing = segment.value === 'requests';
  const route = existing ? '/funding/requests/' + id.value : '/funding/projects/' + id.value + '/requests';
  const result = await props.api(route, existing ? 'PUT' : 'POST', payload);
  editing.value = '';
  preview.value = null;
  const requestId = existing ? id.value : result.id;
  let submissionError = '';
  if (submitNow) {
    try { await props.api('/funding/requests/' + requestId + '/submit', 'POST'); }
    catch (problem) { submissionError = problem.message; }
  }
  if (existing) await refresh();
  else await goTo('/funding/requests/' + requestId);
  if (submissionError) {
    notice.value = '申请已保存，未提交。';
    error.value = submissionError;
  } else {
    notice.value = submitNow ? '经费申请已提交。' : '经费申请已保存。';
  }
});
const update = () => action(async () => {
  await props.api('/funding/projects/' + id.value + '/updates', 'POST', post);
  Object.assign(post, { body: '', parent_id: null });
  await refresh();
});
const previewRequest = () => action(async () => { preview.value = await props.api('/funding/requests/' + id.value + '/preview'); });
const changeRequest = (name) => action(async () => {
  const result = await props.api('/funding/requests/' + id.value + '/' + name, 'POST');
  notice.value = result.message;
  preview.value = null;
  await refresh();
});
const sendVote = () => action(async () => {
  await props.api('/funding/requests/' + id.value + '/vote', 'POST', { decision: vote.decision, reason: vote.reason, amount: vote.decision === 'adjust' ? cost(vote.amountText) : null });
  Object.assign(vote, { reason: '', amountText: '' });
  notice.value = '评审意见已保存。';
  await refresh();
});
const sendRuling = () => action(async () => {
  await props.api('/funding/requests/' + id.value + '/decision', 'PUT', {
    decision: ruling.decision, reason: ruling.reason, public_note: ruling.public_note,
    amount: ruling.decision === 'approve' ? optionalMoney(ruling.amountText) : null,
  });
  Object.assign(ruling, { reason: '', amountText: '', public_note: '' });
  notice.value = '裁决已记录。';
  await refresh();
});
const sendLedger = () => action(async () => {
  await props.api('/funding/requests/' + id.value + '/ledger', 'POST',
    { kind: ledger.kind, amount: ['released', 'consumption'].includes(ledger.kind) ? cost(ledger.amountText) : null,
      platform: ledger.kind === 'issued' ? ledger.platform : '', reference: ledger.kind === 'issued' ? ledger.reference : '',
      reason: ledger.reason, reverses_id: ledger.kind === 'reversed' ? ledger.reverses_id : null });
  Object.assign(ledger, { amountText: '', reason: '', reference: '', reverses_id: '' });
  notice.value = '账本记录已保存。';
  await refresh();
});
const saveSettings = () => action(async () => {
  const payload = Object.fromEntries(moneyFields.map(([key]) => [key, cost(settingsForm[key + 'Text'])]));
  if (payload.small <= 0 || payload.medium <= payload.small || payload.budget <= 0) throw new Error('小额上限须大于 0 且低于中额上限；总预算须大于 0。');
  await props.api('/funding/admin/rules', 'PUT', payload);
  notice.value = '金额规则和总预算已保存。';
  await refresh();
});
const saveLeader = () => action(async () => {
  const response = await props.api('/funding/admin/leaders/' + leader.member_id, 'PUT', { ...leader, leader_id: leader.leader_id || null });
  notice.value = response.message;
  Object.assign(leader, { reason: '', reroute: false });
  await refresh();
});
const selectLeaderMember = () => {
  const existing = settings.value.relationships.find((row) => row.student_id === leader.member_id);
  Object.assign(leader, { leader_id: existing?.leader_id || '', reason: '', reroute: false });
};
const saveEmail = () => action(async () => {
  const response = await props.api('/funding/contact', 'PUT', { email: email.value });
  notice.value = response.message;
  await refresh();
});
const readNotice = (noticeId) => action(async () => {
  await props.api('/funding/notices/' + noticeId + '/read', 'POST');
  await refresh();
});
const upload = (event) => {
  const input = event.target;
  const file = input.files?.[0];
  if (!file) return;
  return action(async () => {
    if (file.size > 1048576) throw new Error('附件不得超过 1 MiB。');
    const content = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = reject;
      reader.onload = () => resolve(String(reader.result).split(',')[1]);
      reader.readAsDataURL(file);
    });
    await props.api('/funding/requests/' + id.value + '/attachments', 'POST', { name: file.name, content });
    input.value = '';
    preview.value = null;
    notice.value = '附件已上传。';
    await refresh();
  });
};
const groups = computed(() => lists.value?.groups || []);
const groupMax = (currency) => Math.max(1, ...groups.value.filter((row) => row.currency === currency).map((row) => row.approved));
const download = () => action(async () => {
  const response = await fetch('/api/funding/export?' + searchParams(), { credentials: 'same-origin' });
  if (!response.ok) throw new Error('导出未完成，请重试。');
  const object = URL.createObjectURL(await response.blob());
  const anchor = document.createElement('a');
  anchor.href = object;
  anchor.download = 'funding.csv';
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(object), 2000);
});
</script>

<template>
  <div class="page-heading admin-heading"><div><h1>API 经费</h1></div>
    <nav class="admin-nav" aria-label="经费导航"><a href="/funding" @click.prevent="goTo('/funding')">项目与申请</a><a href="/funding/tasks" @click.prevent="goTo('/funding/tasks')">审批与通知</a><a v-if="approvedAdmin" href="/funding/settings" @click.prevent="goTo('/funding/settings')">规则与预算</a></nav>
  </div>
  <p v-if="notice" class="notice" role="status">{{ notice }}</p><p v-if="error" class="error" role="alert">{{ error }}</p>
  <p v-if="loading" class="muted" role="status">正在加载经费数据…</p>

  <section v-if="editing" class="panel admin-section funding-editor" aria-labelledby="funding-form-heading">
    <h2 id="funding-form-heading" ref="formHeading" tabindex="-1">
      {{ editing === 'project' ? (id ? '编辑项目' : '新建项目') : (segment === 'requests' ? '编辑经费申请' : '新一轮经费申请') }}
    </h2>
    <form class="form-stack switch-row" @submit.prevent="editing === 'project' ? saveProject() : saveProposal($event.submitter?.value === 'submit')">
      <label v-if="editing === 'project'">项目名称<input v-model.trim="project.name" maxlength="100" required></label>
      <template v-else>
        <label>申请金额（{{ record.request?.currency || record.currency }}）<input v-model.trim="proposal.amountText" inputmode="decimal" placeholder="例如 1000.00" required></label>
        <div class="form-grid">
          <label>开始日期<input v-model="proposal.start_date" type="date" required></label>
          <label>结束日期<input v-model="proposal.end_date" type="date" :min="proposal.start_date || undefined" required></label>
        </div>
      </template>
      <div>
        <label v-if="participantOptions.some((person) => !currentForm.participant_ids.includes(person.id))">参与人（选填）
          <select v-model="participantChoice" @change="addParticipant"><option value="">添加一位成员</option>
            <option v-for="person in participantOptions.filter((item) => !currentForm.participant_ids.includes(item.id))" :key="person.id" :value="person.id">{{ person.name }} · {{ person.rank }}</option>
          </select>
        </label>
        <p v-else-if="editing === 'proposal' && !currentForm.participant_ids.length" class="muted">需要共同申请时，可先在项目中添加参与人。</p>
        <ul v-if="currentForm.participant_ids.length" class="participant-list" aria-label="已选参与人">
          <li v-for="memberId in currentForm.participant_ids" :key="memberId"><span>{{ participantName(memberId) }}</span><button class="quiet" type="button" :aria-label="'移除 ' + participantName(memberId)" @click="removeParticipant(memberId)">×</button></li>
        </ul>
      </div>
      <label>备注（选填）<textarea v-model.trim="currentForm.note" rows="3" maxlength="2000" :placeholder="editing === 'proposal' ? '可简要说明经费用途' : '可简要说明项目内容'"></textarea></label>
      <details v-if="editing === 'project' && id" class="funding-more">
        <summary>项目状态</summary>
        <label>状态<select v-model="project.status"><option v-for="(label, key) in projectStatuses" :key="key" :value="key">{{ label }}</option></select></label>
      </details>
      <p v-if="editing === 'proposal' && !canSubmitForm" class="muted">
        {{ record.project.status !== 'active' ? '项目进行中时可提交审批。' : '项目负责人可以提交审批。' }}
      </p>
      <div class="actions">
        <button v-if="editing === 'project'" class="button" :disabled="busy">保存项目</button>
        <template v-else>
          <button v-if="canSubmitForm" class="button" value="submit" :disabled="busy">提交审批</button>
          <button :class="canSubmitForm ? 'button secondary' : 'button'" value="save" :disabled="busy">{{ segment === 'requests' && record.request.status === 'revision' ? '仅保存' : '保存草稿' }}</button>
        </template>
        <button class="quiet" type="button" @click="editing = ''">取消</button>
      </div>
    </form>
  </section>

  <template v-if="!segment && lists">
    <p v-if="!lists.rules" class="notice">老师配置金额规则和预算后，即可提交经费申请。现在可以创建项目、保存草稿。</p>
    <section class="panel admin-section">
      <div class="section-head"><h2>{{ view === 'projects' ? '项目' : '经费申请' }}</h2><div class="actions"><button class="button secondary compact" :aria-pressed="view === 'projects'" @click="selectView('projects')">项目</button><button class="button secondary compact" :aria-pressed="view === 'requests'" @click="selectView('requests')">申请</button><button class="button compact" @click="startProject()">新建项目</button></div></div>
      <form class="filters" @submit.prevent="applyFilters()">
        <label class="grow">项目名称<input v-model.trim="filters.q" type="search" maxlength="120"></label>
        <label v-if="view === 'requests'">审批状态<select v-model="filters.status"><option value="">全部状态</option><option v-for="status in lists.options.status" :key="status" :value="status">{{ statuses[status] }}</option></select></label>
        <label class="funding-check"><input v-model="filters.mine" type="checkbox"> {{ view === 'projects' ? '我的项目' : '我的申请' }}</label>
        <button class="button secondary" :disabled="busy">筛选</button>
        <button v-if="filters.q || filters.status || filters.mine || filters.start || filters.end" class="quiet" type="button" @click="clearFilters">清除</button>
        <button v-if="view === 'requests'" class="quiet" type="button" @click="download">导出 CSV</button>
      </form>
      <details v-if="view === 'requests'" class="funding-more"><summary>按提交日期筛选</summary><form class="filters" @submit.prevent="applyFilters()">
        <label>从<input v-model="filters.start" type="date"></label><label>至<input v-model="filters.end" type="date" :min="filters.start || undefined"></label>
        <button class="button secondary">应用日期</button>
      </form></details>
      <details v-if="lists.summary.length" class="funding-more"><summary>经费统计</summary><div class="funding-stats">
        <article v-for="item in lists.summary" :key="item.currency" class="approval-card"><h3>{{ item.currency }} · {{ item.requests }} 笔 / {{ item.projects }} 项目</h3><dl class="facts">
          <div><dt>申请</dt><dd>{{ amount(item.amount, item.currency) }}</dd></div><div><dt>待审预占</dt><dd>{{ amount(item.reserved, item.currency) }}</dd></div>
          <div><dt>已批准</dt><dd>{{ amount(item.approved, item.currency) }}</dd></div><div><dt>已发放</dt><dd>{{ amount(item.issued, item.currency) }}</dd></div>
          <div><dt>待发放</dt><dd>{{ amount(item.pending_issue, item.currency) }}</dd></div><div><dt>实际消耗</dt><dd>{{ amount(item.consumption, item.currency) }}（覆盖 {{ item.covered }}/{{ item.requests }}）</dd></div>
          <div><dt>通过率</dt><dd>{{ item.decisions ? Math.round(100 * item.approved_count / item.decisions) + '%（已决定笔数）' : '—' }}</dd></div>
        </dl></article>
      </div>
      <div v-if="groups.length" class="funding-chart"><h3>每月批准金额</h3>
        <div v-for="item in groups" :key="item.currency + item.group" class="funding-bar"><span>{{ item.group || '未分类' }}</span><meter min="0" :max="groupMax(item.currency)" :value="item.approved">{{ item.approved }}</meter><span>{{ amount(item.approved, item.currency) }}</span></div>
      </div></details>
      <div v-if="view === 'projects'" class="approval-list"><p v-if="!lists.projects.length" class="muted">暂无可见项目。</p>
        <article v-for="item in lists.projects" :key="item.id" class="approval-card"><h3><a :href="'/funding/projects/' + item.id" @click.prevent="goTo('/funding/projects/' + item.id)">{{ item.name }}</a></h3><p v-if="item.note || item.topic" class="project-note">{{ item.note || item.topic }}</p><p class="muted">{{ item.owner.name }} · {{ projectStatuses[item.status] }}</p></article>
      </div>
      <template v-else>
        <p class="muted">共 {{ lists.total }} 笔申请</p>
        <div v-if="lists.total" class="table-scroll"><table><thead><tr><th>申请</th><th>起止日期</th><th>状态</th><th>申请额</th><th>已批准</th><th>已发放</th></tr></thead><tbody><tr v-for="item in lists.requests" :key="item.id"><td><a :href="'/funding/requests/' + item.id" @click.prevent="goTo('/funding/requests/' + item.id)">{{ item.project_name }} · #{{ item.id }}</a></td><td>{{ period(item) }}</td><td>{{ statuses[item.status] }}</td><td>{{ amount(item.amount, item.currency) }}</td><td>{{ amount(item.approved_amount, item.currency) }}</td><td>{{ amount(item.issued, item.currency) }}</td></tr></tbody></table></div>
        <div v-if="lists.total > 50" class="actions"><button class="quiet" :disabled="lists.page <= 1" @click="applyFilters(lists.page - 1)">上一页</button><span>第 {{ lists.page }} 页</span><button class="quiet" :disabled="lists.page * 50 >= lists.total" @click="applyFilters(lists.page + 1)">下一页</button></div>
      </template>
    </section>
  </template>

  <template v-if="segment === 'projects' && record">
    <section class="panel admin-section"><div class="section-head"><div><h2>{{ record.project.name }}</h2><p class="muted">{{ projectStatuses[record.project.status] }} · 负责人 {{ record.project.owner.name }}<span v-if="record.project.mentor"> · Mentor {{ record.project.mentor.name }}</span></p></div><div v-if="record.project.editable || record.project.can_start_request" class="actions"><button v-if="record.project.editable" class="button secondary compact" @click="startProject(record.project)">编辑项目</button><button v-if="record.project.can_start_request && !['closed','archived'].includes(record.project.status)" class="button compact" @click="startProposal()">新一轮申请</button></div></div>
      <dl class="facts">
        <div><dt>参与人</dt><dd>{{ record.project.participants.map((member) => member.name).join('、') || '无' }}</dd></div>
        <div v-if="record.project.note"><dt>备注</dt><dd class="funding-text">{{ record.project.note }}</dd></div>
      </dl>
      <details v-if="record.project.topic || record.project.question || record.project.goal || record.project.tags || url(record.project.results_url)" class="funding-more">
        <summary>历史项目资料</summary>
        <dl class="facts">
          <template v-for="[key, label] in [['topic', '主题'], ['question', '研究问题'], ['goal', '总体目标'], ['tags', '标签']]" :key="key">
            <div v-if="record.project[key]"><dt>{{ label }}</dt><dd class="funding-text">{{ record.project[key] }}</dd></div>
          </template>
          <div v-if="url(record.project.results_url)"><dt>成果</dt><dd><a :href="url(record.project.results_url)" target="_blank" rel="noopener noreferrer">查看成果</a></dd></div>
        </dl>
      </details>
    </section>
    <section class="panel admin-section"><h2>申请轮次</h2><p v-if="!record.requests.length" class="muted">暂无申请。</p><div v-else class="table-scroll"><table><thead><tr><th>轮次</th><th>审批状态</th><th>申请额</th><th>批准额</th><th>已发放</th><th>消耗</th></tr></thead><tbody><tr v-for="item in record.requests" :key="item.id"><td><a :href="'/funding/requests/' + item.id" @click.prevent="goTo('/funding/requests/' + item.id)">#{{ item.id }}</a></td><td>{{ statuses[item.status] }}</td><td>{{ amount(item.amount, item.currency) }}</td><td>{{ amount(item.approved_amount, item.currency) }}</td><td>{{ amount(item.issued, item.currency) }}</td><td>{{ amount(item.consumption, item.currency) }}</td></tr></tbody></table></div></section>
    <details v-if="approvedAdmin" class="panel admin-section"><summary>转交项目负责人</summary><p class="muted">处理完草稿和在途申请后即可转交。</p><form class="filters" @submit.prevent="transferProject"><label>新负责人<select v-model="transfer.owner_id" required><option value="">请选择</option><option v-for="person in roster.filter((item) => item.id !== record.project.owner_id)" :key="person.id" :value="person.id">{{ person.name }}</option></select></label><label class="grow">转交备注（选填）<input v-model.trim="transfer.reason" maxlength="500"></label><button class="button secondary" :disabled="busy">转交</button></form></details>
    <section class="panel admin-section"><h2>研究进度与组内讨论</h2><p class="muted">这里的讨论对可见项目成员开放，与保密正式评审分开。</p>
      <form v-if="record.project.status !== 'archived'" class="form-stack switch-row" @submit.prevent="update">
        <label>类型<select v-model="post.kind" @change="post.parent_id = null"><option value="comment">讨论</option><option v-if="record.project.editable || record.project.participants.some((item) => item.id === account.id)" value="progress">发布进度</option></select></label>
        <label>{{ post.parent_id ? '回复进度 #' + post.parent_id : '内容' }}<textarea v-model.trim="post.body" maxlength="2500" rows="3" required></textarea></label><button class="button compact" :disabled="busy">发布</button>
      </form>
      <article v-for="item in record.updates" :key="item.id" class="approval-card switch-row"><strong>{{ item.author?.name }} · {{ item.kind === 'progress' ? '进度 #' + item.id : '讨论' }}<span v-if="item.parent_id"> · 回复 #{{ item.parent_id }}</span></strong><p class="muted">{{ date(item.created_at) }}</p><p class="funding-text">{{ item.body }}</p><button v-if="item.kind === 'progress' && record.project.status !== 'archived'" class="quiet" @click="post.kind = 'comment'; post.parent_id = item.id">回复</button></article>
    </section>
  </template>

  <template v-if="segment === 'requests' && record">
    <section class="panel admin-section">
      <div class="section-head"><div><h2>经费申请 #{{ record.request.id }}</h2><p><a :href="'/funding/projects/' + record.project.id" @click.prevent="goTo('/funding/projects/' + record.project.id)">{{ record.project.name }}</a> · {{ statuses[record.request.status] }}<span v-if="record.request.frozen"> · 已冻结</span></p></div></div>
      <p v-if="record.request.public_note" class="notice switch-row">{{ record.request.public_note }}</p>
      <dl class="facts"><div><dt>经费责任人</dt><dd>{{ record.request.applicant.name }}</dd></div><div><dt>审批档位</dt><dd>{{ tiers[record.request.tier] || '待判定' }}</dd></div><div><dt>截止时间</dt><dd>{{ date(record.request.deadline) }}</dd></div>
        <div><dt>申请额度</dt><dd>{{ amount(record.request.amount, record.request.currency) }}</dd></div><div><dt>批准额度</dt><dd>{{ amount(record.request.approved_amount, record.request.currency) }}</dd></div>
        <div><dt>已发放</dt><dd>{{ amount(record.request.issued, record.request.currency) }}</dd></div><div><dt>待发放</dt><dd>{{ amount(record.request.pending_issue, record.request.currency) }}</dd></div><div><dt>实际消耗</dt><dd>{{ amount(record.request.consumption, record.request.currency) }}<span v-if="record.request.consumed_at"> · {{ date(record.request.consumed_at) }}</span></dd></div>
        <div><dt>起止日期</dt><dd>{{ period(record.request.content) }}</dd></div>
        <div><dt>参与人</dt><dd>{{ record.request.participants.map((member) => member.name).join('、') || '无' }}</dd></div>
        <div v-if="record.request.content.note"><dt>备注</dt><dd class="funding-text">{{ record.request.content.note }}</dd></div>
      </dl>
      <details v-if="record.request.legacy_content" class="funding-more">
        <summary>历史申请材料</summary>
        <dl class="facts"><template v-for="[key, label] in legacyFields" :key="key">
          <div v-if="record.request.legacy_content[key]"><dt>{{ label }}</dt><dd class="funding-text">{{ record.request.legacy_content[key] }}</dd></div>
        </template></dl>
        <div class="actions"><a v-for="(item, index) in (record.request.legacy_content.links || []).filter(url)" :key="item" :href="url(item)" target="_blank" rel="noopener noreferrer">辅助链接 {{ index + 1 }}</a></div>
      </details>
      <div v-if="record.request.attachments.length" class="actions switch-row"><a v-for="file in record.request.attachments" :key="file.id" :href="'/api/funding/requests/' + record.request.id + '/attachments/' + file.id">{{ file.name }}</a></div>
      <details v-if="record.request.editable && !record.request.frozen && ['draft', 'revision'].includes(record.request.status)" class="funding-more">
        <summary>添加附件（选填）</summary>
        <label>PDF、PNG 或 JPEG，大小不超过 1 MiB<input type="file" accept=".pdf,.jpg,.jpeg,.png" :disabled="busy" @change="upload"></label>
      </details>
      <div v-if="record.request.editable && !record.request.frozen" class="actions switch-row">
        <template v-if="['draft','revision'].includes(record.request.status)"><button class="button secondary" @click="startProposal(record.request.content)">编辑内容</button><button v-if="record.request.can_submit" class="button" :disabled="busy" @click="previewRequest">核对规则并预览</button><span v-else class="muted">由项目负责人核对并正式提交。</span></template>
        <button v-if="record.request.status === 'draft' || record.request.can_submit && ['leaders','teacher','revision'].includes(record.request.status)" class="quiet danger" :disabled="busy" @click="changeRequest('withdraw')">撤回</button>
      </div>
      <div v-if="preview" class="notice switch-row"><p>{{ tiers[preview.tier] }} · {{ preview.teacher ? '由老师审批' : '需 ' + preview.required_votes + ' 张通过票' }}</p><p>申请 {{ amount(preview.amount, record.request.currency) }} · 预计截止 {{ date(preview.deadline) }}</p><button class="button compact" :disabled="busy" @click="changeRequest('submit')">确认提交</button></div>
    </section>
    <section v-if="record.request.can_vote || record.request.votes.length" class="panel admin-section"><h2>保密评审</h2><p class="muted">{{ approvedAdmin ? '老师可见全部独立意见。' : '只有你本人和老师能看到你填写的意见。' }}</p>
      <form v-if="record.request.can_vote" class="form-stack switch-row" @submit.prevent="sendVote"><label>结果<select v-model="vote.decision"><option v-for="(label, key) in voting" :key="key" :value="key">{{ label }}</option></select></label><label v-if="vote.decision === 'adjust'">建议金额<input v-model.trim="vote.amountText" inputmode="decimal" required></label><label>理由<textarea v-model.trim="vote.reason" rows="3" maxlength="1500" required></textarea></label><button class="button compact" :disabled="busy">保存意见</button></form>
      <article v-for="item in record.request.votes" :key="item.id" class="approval-card switch-row"><strong>{{ approvedAdmin ? item.reviewer?.name + ' · ' : '' }}{{ voting[item.decision] }} · 版本 {{ item.version }}</strong><p v-if="item.amount">{{ amount(item.amount, record.request.currency) }}</p><p class="funding-text">{{ item.reason }}</p><p class="muted">{{ date(item.created_at) }}</p></article>
    </section>
    <template v-if="approvedAdmin">
      <section v-if="decisionOptions.length" class="panel admin-section"><h2>老师审批</h2>
        <form class="form-stack switch-row" @submit.prevent="sendRuling">
          <label v-if="decisionOptions.length > 1">处理结果<select v-model="ruling.decision"><option v-for="key in decisionOptions" :key="key" :value="key">{{ decisions[key] }}</option></select></label>
          <label v-if="ruling.decision === 'revision'">请说明需要补充什么<textarea v-model.trim="ruling.public_note" rows="3" maxlength="1500" required></textarea></label>
          <details class="funding-more">
            <summary>{{ ruling.decision === 'approve' ? '调整金额或添加说明（选填）' : '添加说明（选填）' }}</summary>
            <label v-if="ruling.decision === 'approve'">批准金额<input v-model.trim="ruling.amountText" inputmode="decimal" :placeholder="decimal(record.request.amount)"></label>
            <label v-if="ruling.decision !== 'revision'">给申请人的说明<textarea v-model.trim="ruling.public_note" rows="2" maxlength="1500"></textarea></label>
            <label>内部备注<textarea v-model.trim="ruling.reason" rows="2" maxlength="1500"></textarea></label>
          </details>
          <button class="button compact" :disabled="busy">{{ decisions[ruling.decision] }}</button>
        </form>
      </section>
      <section v-if="record.request.status === 'approved'" class="panel admin-section"><h2>人工发放与账本</h2><p class="muted">此处只登记已完成的平台操作，不会执行付款或自动发放。</p>
        <form v-if="ledgerOptions.length" class="form-stack switch-row" @submit.prevent="sendLedger">
          <label v-if="ledgerOptions.length > 1">记录类型<select v-model="ledger.kind"><option v-for="key in ledgerOptions" :key="key" :value="key">{{ kinds[key] }}</option></select></label>
          <template v-if="ledger.kind === 'issued'">
            <p>待发放 {{ amount(record.request.pending_issue, record.request.currency) }}</p>
            <div class="form-grid"><label>平台<input v-model.trim="ledger.platform" maxlength="100" required></label><label>平台记录编号<input v-model.trim="ledger.reference" maxlength="150" required></label></div>
          </template>
          <label v-else-if="ledger.kind === 'reversed'">原发放记录<select v-model="ledger.reverses_id" required><option value="">请选择</option><option v-for="item in reversible" :key="item.id" :value="item.id">{{ item.platform }} · {{ item.reference }}</option></select></label>
          <label v-else>金额<input v-model.trim="ledger.amountText" inputmode="decimal" required></label>
          <details class="funding-more"><summary>添加备注（选填）</summary><label>备注<input v-model.trim="ledger.reason" maxlength="1000"></label></details>
          <button class="button compact" :disabled="busy">{{ kinds[ledger.kind] }}</button>
        </form>
        <p v-for="item in record.request.ledger_entries" :key="item.id" class="switch-row">#{{ item.id }} · {{ kinds[item.kind] }} · {{ amount(item.amount, record.request.currency) }} · {{ date(item.created_at) }}</p>
      </section>
      <details class="panel admin-section"><summary>操作审计</summary><p v-for="item in record.request.audit" :key="item.id">{{ date(item.created_at) }} · {{ item.action }} · {{ item.details.reason || '' }}</p></details>
      <details class="panel admin-section"><summary>内容版本记录</summary><details v-for="item in record.request.versions" :key="item.version" class="switch-row"><summary>版本 {{ item.version }} · {{ amount(item.amount, record.request.currency) }} · {{ date(item.created_at) }}</summary><p v-if="item.content.start_date">{{ period(item.content) }}</p><p v-if="item.content.note || item.content.problem" class="funding-text">{{ item.content.note || item.content.problem }}</p><p v-if="item.content.experiment" class="funding-text">{{ item.content.experiment }}</p></details></details>
    </template>
  </template>

  <template v-if="segment === 'tasks' && inbox">
    <section class="panel admin-section"><h2>{{ approvedAdmin ? '待老师处理与待发放' : '待我评审' }}</h2><p v-if="!inbox.tasks.length" class="muted">暂无待办。</p><div v-else class="approval-list"><article v-for="item in inbox.tasks" :key="item.id" class="approval-card"><h3><a :href="'/funding/requests/' + item.id" @click.prevent="goTo('/funding/requests/' + item.id)">{{ item.name }} · #{{ item.id }}</a></h3><p>{{ amount(item.amount, item.currency) }} · {{ item.status === 'approved' ? '待人工发放' : date(item.deadline) }}</p></article></div></section>
    <section class="panel admin-section"><h2>站内通知</h2><p class="muted">{{ inbox.smtp_enabled ? '已配置 SMTP；请检查个人邮箱。' : '邮件未启用，站内通知照常记录。' }}</p>
      <details class="funding-more"><summary>设置邮件通知</summary><form class="filters" @submit.prevent="saveEmail"><label class="grow">通知邮箱（选填）<input v-model.trim="email" type="email" maxlength="254"></label><button class="button secondary" :disabled="busy">保存邮箱</button></form></details>
      <p v-if="!inbox.notices.length" class="muted">暂无通知。</p><div v-else class="approval-list"><article v-for="item in inbox.notices" :key="item.id" class="approval-card"><a :href="'/funding/requests/' + item.request_id" @click.prevent="goTo('/funding/requests/' + item.request_id)">{{ item.body }}</a><p class="muted">{{ date(item.created_at) }}<span v-if="item.email_status === 'failed'"> · 邮件发送失败</span></p><button v-if="!item.read_at" class="quiet" @click="readNotice(item.id)">标为已读</button></article></div>
    </section>
  </template>

  <template v-if="segment === 'settings' && settings && approvedAdmin">
    <section class="panel admin-section"><h2>审批规则与预算</h2><p class="muted">小额和中额上限决定审批流程，总预算用于限制可批准额度。</p><p v-if="settings.rules">已预占 {{ amount(settings.budget.reserved, settings.rules.currency) }} · 已承诺 {{ amount(settings.budget.committed, settings.rules.currency) }} · 可用 {{ amount(settings.budget.available, settings.rules.currency) }}</p>
      <form class="form-stack switch-row" @submit.prevent="saveSettings">
        <div class="form-grid">
          <label v-for="[key, label] in moneyFields" :key="key">{{ label }}（{{ settings.currency }}）
            <input v-model.trim="settingsForm[key + 'Text']" inputmode="decimal" placeholder="0.00" required>
          </label>
        </div>
        <button class="button" :disabled="busy">保存设置</button>
      </form>
      <details class="funding-more"><summary>审批期限与历史设置</summary><p class="muted">评审期 {{ settings.defaults.review_days }} 天，退回补充期限 {{ settings.defaults.revision_days }} 天。</p><p v-for="item in settings.versions" :key="item.id">{{ date(item.created_at) }} · 小额 {{ amount(item.payload.small, item.payload.currency) }} · 中额 {{ amount(item.payload.medium, item.payload.currency) }} · 总预算 {{ amount(item.payload.budget, item.payload.currency) }}</p></details>
    </section>
    <section class="panel admin-section"><h2>设置所属 leader</h2><p class="muted">所属 leader 与 mentor 独立记录，并强制回避本人负责学生的正式评审。</p>
      <form class="form-stack switch-row" @submit.prevent="saveLeader"><div class="form-grid"><label>成员<select v-model="leader.member_id" required @change="selectLeaderMember"><option value="">请选择</option><option v-for="item in roster" :key="item.id" :value="item.id">{{ item.name }} · {{ item.rank }}</option></select></label><label>所属 leader<select v-model="leader.leader_id"><option value="">不绑定</option><option v-for="item in roster.filter((entry) => entry.rank === 'senior' && entry.id !== leader.member_id)" :key="item.id" :value="item.id">{{ item.name }}</option></select></label></div><details class="funding-more"><summary>备注与在途申请</summary><label>备注（选填）<input v-model.trim="leader.reason" maxlength="500"></label><label class="funding-check"><input v-model="leader.reroute" type="checkbox"> 同时重新分配受影响的在途申请，原评审不再计票</label></details><button class="button compact" :disabled="busy">保存关系</button></form>
    </section>
    <section class="panel admin-section"><h2>邮件与审计</h2><p>{{ settings.mail.enabled ? 'SMTP 已配置' : '邮件未启用' }}<span v-for="item in settings.mail.statuses" :key="item.status"> · {{ item.status }} {{ item.total }}</span></p><details class="funding-more"><summary>近期操作记录</summary><p v-for="item in settings.audit" :key="item.id">{{ date(item.created_at) }} · {{ item.entity }} #{{ item.entity_id }} · {{ item.action }}</p></details></section>
  </template>
</template>
