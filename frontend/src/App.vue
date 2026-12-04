<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue';
import Funding from './Funding.vue';

const ranks = ['senior', 'minor', 'intern'];
const mentorRanks = { senior: ['admin'], minor: ['admin', 'senior'], intern: ['senior', 'minor'] };
const minPasswordLength = 6;
const maxPasswordLength = 128;
const account = ref(null);
const csrf = ref('');
const demo = ref(false);
const loading = ref(true);
const saving = ref(false);
const error = ref('');
const notice = ref('');
const path = ref(location.pathname);
const details = ref(null);
const directory = ref(null);
const approvals = ref(null);
const members = ref([]);
const login = reactive({ username: '', password: '' });
const registration = reactive({ name: '', preferred: '', requested_rank: 'intern', mentor_rank: '', mentor_username: '', school: '', department: '', password: '', confirm: '' });
const identity = reactive({ name: '', preferred: '' });
const profile = reactive({ email: '', school: '', department: '', internship: '', homepage: '', publications: '', mentor: false, operations: false });
const profileMentor = ref(null);
const password = reactive({ current: '', password: '', confirm: '' });
const filters = reactive({ q: '', rank: '', role: '' });
const removal = reactive({ member_id: '', reason: '' });
const drafts = reactive({});
let navigation = 0;

const auth = computed(() => ['/login', '/register', '/account/name'].includes(path.value));
const admin = computed(() => account.value?.kind === 'admin');
const approvalPage = computed(() => path.value === '/admin' || path.value === '/approvals');
const fundingPage = computed(() => path.value === '/funding' || path.value.startsWith('/funding/'));
const displayDate = (stamp) => stamp ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'medium' }).format(stamp * 1000) : '';
const mentorLabel = (mentor) => mentor ? `${mentor.name} · ${mentor.rank}` : '待管理员补填';
const link = (url) => /^https?:\/\//i.test(url || '') ? url : undefined;

async function api(endpoint, method = 'GET', payload) {
  const writing = method !== 'GET';
  const response = await fetch(`/api${endpoint}`, {
    method,
    headers: writing ? { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf.value } : {},
    body: writing ? JSON.stringify(payload || {}) : undefined,
    credentials: 'same-origin',
  });
  const result = await response.json().catch(() => ({}));
  if ('csrf' in result) {
    csrf.value = result.csrf;
    account.value = result.account;
    demo.value = result.demo;
  }
  if (!response.ok) {
    const detail = result.detail;
    throw Object.assign(new Error(detail?.message || detail || '请求未完成，请稍后重试。'),
      { status: response.status, href: detail?.href });
  }
  return result;
}

function target(url) {
  const requested = new URL(url, location.origin).pathname;
  if (!account.value) return ['/login', '/register'].includes(requested) ? url : '/login';
  if (!account.value.pinyin_ready && !admin.value) return '/account/name';
  if (['/login', '/register', '/account/name'].includes(requested)) return admin.value ? '/admin' : '/';
  return url;
}

async function go(url, replace = false, keepNotice = false) {
  const current = ++navigation;
  const destination = new URL(target(url), location.origin);
  const relative = destination.pathname + destination.search + destination.hash;
  if (relative !== location.pathname + location.search + location.hash) {
    history[replace ? 'replaceState' : 'pushState'](null, '', relative);
  }
  path.value = destination.pathname;
  error.value = '';
  if (!keepNotice) notice.value = '';
  loading.value = true;
  const selected = path.value;
  try {
    if (selected === '/') {
      Object.assign(filters, { q: destination.searchParams.get('q') || '', rank: destination.searchParams.get('rank') || '', role: destination.searchParams.get('role') || '' });
      const result = await api('/members' + destination.search);
      if (current === navigation) directory.value = result;
    } else if (/^\/members\/\d+$/.test(selected)) {
      const result = await api(selected);
      if (current === navigation) details.value = result;
    } else if (selected === '/profile') {
      const { assigned_mentor, ...fields } = await api('/profile');
      if (current === navigation) {
        Object.assign(profile, fields);
        profileMentor.value = assigned_mentor;
      }
    } else if (['/admin', '/approvals'].includes(selected)) {
      const [result, accountList] = await Promise.all([api('/approvals'), selected === '/admin' ? api('/admin/members') : null]);
      if (current === navigation) {
        approvals.value = result;
        members.value = accountList?.members || [];
        for (const row of [...result.applications, ...members.value]) {
          drafts[row.id] = { rank: row.student_rank, mentor_id: row.mentor_id || '' };
        }
      }
    }
  } catch (problem) {
    if (current !== navigation) return;
    if (problem.status === 401) {
      account.value = null;
      try { await api('/session'); }
      catch (sessionError) { error.value = sessionError.message; return; }
      if (!account.value) return go('/login', true);
    }
    error.value = problem.message;
  } finally {
    if (current === navigation) {
      loading.value = false;
      if (destination.hash) requestAnimationFrame(() => document.getElementById(destination.hash.slice(1))?.scrollIntoView());
      else scrollTo(0, 0);
    }
  }
}

async function submit(action) {
  if (saving.value) return;
  saving.value = true;
  error.value = '';
  notice.value = '';
  try { await action(); }
  catch (problem) { error.value = problem.message; }
  finally { saving.value = false; }
}

const signIn = () => submit(async () => {
  try { await api('/login', 'POST', login); }
  finally { login.password = ''; }
  await go(admin.value ? '/admin' : '/');
});
const signOut = () => submit(async () => { await api('/logout', 'POST'); await go('/login', true); });
const signUp = () => submit(async () => {
  const result = await api('/register', 'POST', registration);
  Object.assign(registration, { password: '', confirm: '' });
  login.username = result.username;
  notice.value = `${result.message} 请记下登录 ID：${result.username}。`;
  await go('/login', true, true);
});
const saveIdentity = () => submit(async () => {
  const result = await api('/account/name', 'PUT', identity);
  await api('/session');
  notice.value = result.message;
  await go('/profile', true, true);
});
const saveProfile = () => submit(async () => {
  const result = await api('/profile', 'PUT', admin.value ? { email: profile.email } : profile);
  notice.value = result.message;
  if (!admin.value) await go(`/members/${result.member_id}`, false, true);
});
const savePassword = () => submit(async () => {
  try { await api('/admin/password', 'PUT', password); }
  finally { Object.assign(password, { current: '', password: '', confirm: '' }); }
  notice.value = '密码已更换，请重新登录。';
  await go('/login', true, true);
});
const reloadWith = (endpoint, method, payload, section) => submit(async () => {
  const result = await api(endpoint, method, payload);
  if (endpoint === '/approvals/removals') Object.assign(removal, { member_id: '', reason: '' });
  notice.value = result.message;
  await go(path.value + '#' + section, true, true);
});
const search = () => {
  const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
  return go(query.size ? '/?' + query : '/');
};
const mentorOptions = (row) => (approvals.value?.mentors || []).filter((item) =>
  item.id !== row.id && mentorRanks[drafts[row.id]?.rank]?.includes(item.rank));
const changeDraftRank = (row) => {
  if (!mentorOptions(row).some((item) => item.id === drafts[row.id].mentor_id)) drafts[row.id].mentor_id = '';
};
const review = (row, decision) => reloadWith(`/approvals/applications/${row.id}`, 'POST',
  admin.value && decision === 'approved'
    ? { decision, rank: drafts[row.id].rank, mentor_id: drafts[row.id].mentor_id || null }
    : { decision }, 'applications');
const browserBack = () => go(location.pathname + location.search + location.hash, true);

onMounted(async () => {
  window.addEventListener('popstate', browserBack);
  try { await api('/session'); await browserBack(); }
  catch (problem) { error.value = problem.message; loading.value = false; }
});
onUnmounted(() => window.removeEventListener('popstate', browserBack));
</script>

<template>
  <a class="skip" href="#main">跳到内容</a>
  <header class="topbar">
    <div class="wrap topbar-inner">
      <a class="brand nav-brand" href="/" @click.prevent="go('/')">
        <span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
        <span>OpenDCAI<small>Lab Workspace</small></span>
      </a>
      <nav v-if="account" class="site-nav" aria-label="主导航">
        <a href="/" :aria-current="path === '/' ? 'page' : undefined" @click.prevent="go('/')">成员名录</a>
        <a href="/profile" :aria-current="path === '/profile' ? 'page' : undefined" @click.prevent="go('/profile')">我的资料</a>
        <a href="/funding" :aria-current="fundingPage ? 'page' : undefined" @click.prevent="go('/funding')">API 经费</a>
        <a v-if="account.can_review" href="/approvals" :aria-current="path === '/approvals' ? 'page' : undefined" @click.prevent="go('/approvals')">审批中心</a>
        <a v-if="admin" href="/admin" :aria-current="path === '/admin' ? 'page' : undefined" @click.prevent="go('/admin')">管理后台</a>
      </nav>
      <div v-if="account" class="who"><span>{{ account.name }}</span><span :class="'tag nav-user-rank rank-' + account.rank">{{ account.rank }}</span><button class="quiet" :disabled="saving" @click="signOut">退出</button></div>
      <span v-else class="scope"><span></span>{{ demo ? '公开测试' : '仅限组内成员' }}</span>
    </div>
  </header>

  <main id="main" class="wrap main" :class="{ 'admin-layout': approvalPage }">
    <p v-if="demo" class="notice">HTTP 测试环境 · 请勿填写真实资料或常用密码。</p>
    <p v-if="notice" class="notice" role="status">{{ notice }}</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="loading" class="panel muted" role="status">正在加载…</p>

    <Funding v-else-if="fundingPage && account" :api="api" :go="go" :account="account" :path="path" />

    <div v-else-if="auth" class="auth-grid">
      <section class="auth-intro"><div class="intro-copy"><div class="eyebrow">OPENDCAI / LAB WORKSPACE</div><h1>课题组工作台</h1><p>查看组内成员的研究与发表，找到导师或运维同学。</p></div><span class="scope on-dark">组内工作台</span></section>
      <section class="auth-panel">
        <nav v-if="path !== '/account/name'" class="auth-tabs" aria-label="账号入口">
          <a href="/login" :aria-current="path === '/login' ? 'page' : undefined" @click.prevent="go('/login')">登录</a>
          <a href="/register" :aria-current="path === '/register' ? 'page' : undefined" @click.prevent="go('/register')">学生注册</a>
        </nav>
        <template v-if="path === '/login'">
          <h2>登录工作台</h2><p class="muted">学生用姓名拼音登录，组内显示中文姓名。</p>
          <form class="form-stack" @submit.prevent="signIn">
            <label>登录 ID<input v-model.trim="login.username" maxlength="126" autocomplete="username" required></label>
            <label>密码<input v-model="login.password" type="password" :maxlength="maxPasswordLength" autocomplete="current-password" required></label>
            <button class="button full" :disabled="saving">登录</button>
          </form>
        </template>
        <template v-else-if="path === '/register'">
          <h2>学生注册</h2><p class="muted">填写职级和导师，审批通过后即可登录。</p>
          <form class="form-stack" @submit.prevent="signUp">
            <label>中文姓名<input v-model.trim="registration.name" maxlength="20" required></label>
            <div class="form-grid">
              <label>申请职级<select v-model="registration.requested_rank" @change="registration.mentor_rank = registration.requested_rank === 'senior' ? 'admin' : ''"><option v-for="rank in [...ranks].reverse()" :key="rank">{{ rank }}</option></select></label>
              <label>导师职级<select v-model="registration.mentor_rank" :disabled="registration.requested_rank === 'senior'" required><option value="">请选择</option><option v-for="rank in mentorRanks[registration.requested_rank]" :key="rank">{{ rank }}</option></select></label>
            </div>
            <label>导师登录 ID<input v-model.trim="registration.mentor_username" maxlength="126" placeholder="填写导师提供的登录 ID" required></label>
            <div class="form-grid">
              <label>密码<input v-model="registration.password" type="password" :minlength="minPasswordLength" :maxlength="maxPasswordLength" :placeholder="'至少 ' + minPasswordLength + ' 个字符'" autocomplete="new-password" required></label>
              <label>确认密码<input v-model="registration.confirm" type="password" :minlength="minPasswordLength" :maxlength="maxPasswordLength" autocomplete="new-password" required></label>
            </div>
            <details class="form-options">
              <summary>补充资料（选填）</summary>
              <label>姓名拼音<input v-model.trim="registration.preferred" maxlength="120" pattern="[A-Za-z]+" placeholder="留空则自动生成"></label>
              <div class="form-grid"><label>学校<input v-model.trim="registration.school" maxlength="120"></label><label>学院<input v-model.trim="registration.department" maxlength="120"></label></div>
            </details>
            <button class="button full" :disabled="saving">提交注册申请</button>
          </form>
        </template>
        <template v-else>
          <h2>补充中文姓名</h2><p class="muted">资料和密码不变，登录 ID 会更新为姓名拼音。</p>
          <form class="form-stack" @submit.prevent="saveIdentity"><label>中文姓名<input v-model.trim="identity.name" maxlength="20" required></label><label>姓名拼音（选填）<input v-model.trim="identity.preferred" maxlength="120" pattern="[A-Za-z]+"></label><button class="button" :disabled="saving">保存姓名</button></form>
        </template>
      </section>
    </div>

    <template v-else-if="path === '/' && directory && !error">
      <section class="directory-hero">
        <div><div class="eyebrow">OPENDCAI / MEMBER DIRECTORY</div><h1>成员名录</h1><p>查找组内同学，查看个人主页、论文与职能。</p></div>
        <dl class="stats"><div><dt>成员</dt><dd>{{ directory.counts.total }}</dd></div><div><dt>Mentor</dt><dd>{{ directory.counts.mentor }}</dd></div><div><dt>运维</dt><dd>{{ directory.counts.operations }}</dd></div></dl>
      </section>
      <section class="listing">
        <div class="section-head"><div><h2>组内成员</h2><p class="muted">当前显示 {{ directory.members.length }} 名成员</p></div></div>
        <form class="filters" @submit.prevent="search">
          <label class="grow">搜索成员<input v-model.trim="filters.q" type="search" maxlength="120" placeholder="中文姓名、学校、学院或实习地点"></label>
          <label>成员职级<select v-model="filters.rank"><option value="">全部职级</option><option v-for="rank in ranks" :key="rank">{{ rank }}</option></select></label>
          <label>组内职能<select v-model="filters.role"><option value="">全部职能</option><option value="mentor">Mentor</option><option value="operations">运维</option></select></label>
          <button class="button">搜索</button><a class="button secondary" href="/" @click.prevent="go('/')">清除</a>
        </form>
        <div v-if="directory.members.length" class="member-grid">
          <article v-for="member in directory.members" :key="member.id" class="member-card">
            <div class="member-head"><span class="avatar">{{ member.name.slice(0, 1) }}</span><div class="member-name"><h3><a :href="'/members/' + member.id" @click.prevent="go('/members/' + member.id)">{{ member.name }}</a></h3><p class="member-affiliation">{{ [member.school, member.department].filter(Boolean).join(' · ') || '暂未填写院校' }}</p></div></div>
            <div class="tags"><span :class="'tag rank-' + member.student_rank">{{ member.student_rank }}</span><span v-if="member.mentor" class="tag mentor">Mentor</span><span v-if="member.operations" class="tag operations">运维</span></div>
            <div class="card-foot"><span>{{ member.publication_count }} 条发表</span><a :href="'/members/' + member.id" @click.prevent="go('/members/' + member.id)">查看资料</a></div>
          </article>
        </div><p v-else class="empty">暂无匹配的成员。</p>
      </section>
    </template>

    <template v-else-if="path.startsWith('/members/') && details && !error">
      <div class="breadcrumb"><a href="/" @click.prevent="go('/')">成员名录</a><span>/</span><span>成员资料</span></div>
      <section class="profile-banner"><span class="avatar large">{{ details.name.slice(0, 1) }}</span><div class="profile-name"><div class="eyebrow">MEMBER PROFILE</div><h1>{{ details.name }}</h1><div class="tags"><span :class="'tag rank-' + details.student_rank">{{ details.student_rank }}</span><span v-if="details.mentor" class="tag mentor">Mentor</span><span v-if="details.operations" class="tag operations">运维</span></div></div><a v-if="details.id === account?.id" class="button secondary" href="/profile" @click.prevent="go('/profile')">编辑资料</a></section>
      <div class="detail-grid"><section class="panel"><h2>基本资料</h2><dl class="facts">
        <div><dt>学校</dt><dd>{{ details.school || '未填写' }}</dd></div><div><dt>学院</dt><dd>{{ details.department || '未填写' }}</dd></div><div><dt>实习地点</dt><dd>{{ details.internship || '未填写' }}</dd></div><div><dt>导师</dt><dd>{{ mentorLabel(details.assigned_mentor) }}</dd></div><div><dt>个人主页</dt><dd><a v-if="link(details.homepage)" :href="link(details.homepage)" target="_blank" rel="noopener noreferrer">访问个人主页</a><span v-else>未填写</span></dd></div><div><dt>更新日期</dt><dd>{{ displayDate(details.updated_at) }}</dd></div>
      </dl></section><section class="panel"><h2>论文与发表</h2><ul v-if="details.papers.length" class="papers"><li v-for="([title, url], index) in details.papers" :key="index"><a v-if="link(url)" :href="link(url)" target="_blank" rel="noopener noreferrer">{{ title }}</a><span v-else>{{ title }}</span></li></ul><p v-else class="muted">暂未填写发表记录。</p></section></div>
    </template>

    <template v-else-if="path === '/profile' && account">
      <template v-if="admin">
        <div class="page-heading"><h1>编辑我的资料</h1></div>
        <form class="panel form-stack" @submit.prevent="saveProfile">
          <label>邮箱（选填）<input v-model.trim="profile.email" type="email" autocomplete="email" maxlength="254"></label>
          <p class="muted">仅自己可见，可用于接收站内事项的邮件通知。</p>
          <button class="button" :disabled="saving">保存资料</button>
        </form>
      </template>
      <template v-else>
      <div class="page-heading"><div class="eyebrow">MY PROFILE</div><h1>编辑我的资料</h1><p class="muted">资料仅对已登录的组内成员可见。</p></div>
      <form class="edit-form" @submit.prevent="saveProfile">
        <section class="panel form-stack"><h2>基本资料</h2>
          <dl class="identity-strip"><div><dt>组内显示</dt><dd>{{ account.name }}</dd></div><div><dt>登录 ID</dt><dd>{{ account.username }}</dd></div><div><dt>职级</dt><dd>{{ account.rank }}</dd></div><div><dt>导师</dt><dd>{{ mentorLabel(profileMentor) }}</dd></div></dl>
          <div class="form-grid"><label>学校<input v-model.trim="profile.school" maxlength="120"></label><label>学院<input v-model.trim="profile.department" maxlength="120"></label><label>实习地点<input v-model.trim="profile.internship" maxlength="120"></label><label>个人主页<input v-model.trim="profile.homepage" type="url" maxlength="500"></label></div>
        </section>
        <section class="panel form-stack"><h2>联系邮箱</h2>
          <label>邮箱（选填）<input v-model.trim="profile.email" type="email" autocomplete="email" maxlength="254"></label>
          <p class="muted">仅自己可见，可用于接收站内事项的邮件通知。</p>
        </section>
        <section class="panel form-stack"><h2>发表与组内职能</h2><label>论文与发表<textarea v-model.trim="profile.publications" rows="6" maxlength="5000" placeholder="论文标题 | https://example.com/paper"></textarea></label><p class="muted">每行一条，最多 25 条。</p><div class="checks"><label><input v-model="profile.mentor" type="checkbox"> Mentor</label><label><input v-model="profile.operations" type="checkbox"> 运维</label></div></section>
        <div class="actions"><button class="button" :disabled="saving">保存资料</button><a class="button secondary" :href="'/members/' + account.id" @click.prevent="go('/members/' + account.id)">查看我的资料</a></div>
      </form>
      </template>
    </template>

    <template v-else-if="path === '/admin/password' && admin">
      <div class="page-heading"><h1>修改管理员密码</h1><p class="muted">更换密码后，现有管理员会话将全部退出。</p></div>
      <form class="panel password-panel form-stack" @submit.prevent="savePassword">
        <label>当前密码<input v-model="password.current" type="password" :maxlength="maxPasswordLength" autocomplete="current-password" required></label>
        <label>新密码<input v-model="password.password" type="password" :minlength="minPasswordLength" :maxlength="maxPasswordLength" :placeholder="'至少 ' + minPasswordLength + ' 个字符'" autocomplete="new-password" required></label>
        <label>确认新密码<input v-model="password.confirm" type="password" :minlength="minPasswordLength" :maxlength="maxPasswordLength" autocomplete="new-password" required></label>
        <button class="button" :disabled="saving">保存新密码</button>
      </form>
    </template>

    <template v-else-if="approvalPage && approvals && account?.can_review && (path !== '/admin' || admin)">
      <div class="page-heading admin-heading"><div><div class="eyebrow">OPENDCAI / APPROVALS</div><h1>{{ path === '/admin' ? '管理后台' : '审批中心' }}</h1><p class="muted">处理入组、移出与成员管理。</p></div><nav class="admin-nav" aria-label="审批导航"><a href="#applications">入组</a><a href="#removals">移出</a><a href="#expenses">经费</a><a v-if="path === '/admin'" href="#accounts">学生账号</a><a v-if="admin" href="/admin/password" @click.prevent="go('/admin/password')">修改密码</a></nav></div>
      <section id="applications" class="panel admin-section">
        <h2>入组审批 <span class="tag">{{ approvals.applications.length }}</span></h2>
        <p class="muted">管理员或有权处理的 senior 任一通过即可。intern 的导师为 minor 时，由该导师上一级 senior 或管理员审批。</p>
        <div v-if="approvals.applications.length" class="approval-list">
          <article v-for="row in approvals.applications" :key="row.id" class="approval-card">
            <h3>{{ row.name }} <span :class="'tag rank-' + row.student_rank">{{ row.student_rank }}</span></h3>
            <p class="muted">{{ row.username }} · {{ [row.school, row.department].filter(Boolean).join(' · ') || '未填写院校' }}</p>
            <p>导师：{{ mentorLabel(row.assigned_mentor) }}</p><p v-if="row.assigned_senior">指定 senior：{{ row.assigned_senior.name }}</p><p v-else-if="!row.routing_valid" class="muted">导师或审批链待确认</p>
            <div v-if="admin" class="form-grid"><label>职级<select v-model="drafts[row.id].rank" @change="changeDraftRank(row)"><option v-for="rank in ranks" :key="rank">{{ rank }}</option></select></label><label>导师<select v-model="drafts[row.id].mentor_id"><option value="">请选择</option><option v-for="item in mentorOptions(row)" :key="item.id" :value="item.id">{{ item.name }} · {{ item.rank }}</option></select></label></div>
            <div class="actions"><button class="button compact" :disabled="saving || (admin && !drafts[row.id].mentor_id)" @click="review(row, 'approved')">通过</button><button v-if="admin" class="quiet danger" :disabled="saving" @click="review(row, 'rejected')">拒绝</button></div>
          </article>
        </div><p v-else class="muted">暂无你可审批的入组申请。</p>
      </section>
      <section id="removals" class="panel admin-section">
        <h2>成员移出 <span class="tag">{{ approvals.removals.length }}</span></h2><p class="muted">通过后停用账号并保留资料。senior 不能审批自己提交的申请。</p>
        <form v-if="approvals.removal_candidates.length" class="filters" @submit.prevent="reloadWith('/approvals/removals', 'POST', removal, 'removals')">
          <label>拟移出成员<select v-model="removal.member_id" required><option value="">请选择</option><option v-for="row in approvals.removal_candidates" :key="row.id" :value="row.id">{{ row.name }} · {{ row.rank }}</option></select></label>
          <label class="grow">移出理由<input v-model.trim="removal.reason" maxlength="500" required></label><button class="button secondary" :disabled="saving">提交申请</button>
        </form>
        <div v-if="approvals.removals.length" class="approval-list"><article v-for="item in approvals.removals" :key="item.id" class="approval-card"><h3>{{ item.member.name }} <span :class="'tag rank-' + item.member.rank">{{ item.member.rank }}</span></h3><p>{{ item.reason }}</p><p class="muted">提交人：{{ item.requester || '原账号已移除' }}</p><div v-if="item.can_decide" class="actions"><button class="button compact" :disabled="saving" @click="reloadWith('/approvals/removals/' + item.id, 'POST', { decision: 'approved' }, 'removals')">通过</button><button class="quiet danger" :disabled="saving" @click="reloadWith('/approvals/removals/' + item.id, 'POST', { decision: 'rejected' }, 'removals')">拒绝</button></div><p v-else class="muted">等待其他审批人</p></article></div>
        <p v-else class="muted">暂无待审批的移出申请。</p>
      </section>
      <section id="expenses" class="panel admin-section"><h2>经费审批</h2><a class="button secondary switch-row" href="/funding?view=todo" @click.prevent="go('/funding?view=todo')">待我处理的经费申请</a><a v-if="admin" class="button secondary switch-row" href="/funding/settings" @click.prevent="go('/funding/settings')">经费规则与成员</a></section>
      <section v-if="path === '/admin'" id="accounts" class="panel admin-section">
        <h2>学生账号 <span class="tag">{{ members.length }}</span></h2>
        <div v-if="members.length" class="approval-list">
          <article v-for="row in members" :key="row.id" class="approval-card">
            <h3><a :href="'/members/' + row.id" @click.prevent="go('/members/' + row.id)">{{ row.name }}</a> <span class="tag">{{ row.active ? '正常' : '已停用' }}</span></h3><p class="muted">{{ row.username }} · {{ row.school || '未填写院校' }}</p>
            <form @submit.prevent="reloadWith('/admin/members/' + row.id + '/rank', 'PUT', drafts[row.id], 'accounts')">
              <div class="form-grid"><label>职级<select v-model="drafts[row.id].rank" @change="changeDraftRank(row)"><option v-for="rank in ranks" :key="rank">{{ rank }}</option></select></label><label>导师<select v-model="drafts[row.id].mentor_id" required><option value="">请选择</option><option v-for="item in mentorOptions(row)" :key="item.id" :value="item.id">{{ item.name }} · {{ item.rank }}</option></select></label></div>
              <div class="actions"><button class="button secondary compact" :disabled="saving">保存职级和导师</button><button v-if="!row.active" type="button" class="quiet" :disabled="saving" @click="reloadWith('/admin/members/' + row.id + '/restore', 'POST', {}, 'accounts')">恢复账号</button></div>
            </form>
          </article>
        </div><p v-else class="muted">暂无学生账号。</p>
      </section>
    </template>
  </main>
  <footer class="wrap footer"><span>OpenDCAI · 课题组工作台</span><span>{{ demo ? '独立测试数据库' : '组内资料，请勿转发' }}</span></footer>
</template>
