/* ===================================================================
   Box Office — Event Console
   A plain-JS frontend for the FastAPI Event & Workshop Management API.
   No build step. Edit directly and refresh the page to see changes.
   =================================================================== */

// The API address is set here, in the background. When the page is served by FastAPI
// (http://localhost:8000/console/) it uses the same server; otherwise it falls back to localhost:8000.
const DEFAULT_API = location.pathname.startsWith('/console')
  ? `${location.origin}/api/v1`
  : 'http://localhost:8000/api/v1';

const EVENTS_PAGE_SIZE = 12;
const USERS_PAGE_SIZE = 20;
const SEARCH_DEBOUNCE_MS = 300;

const state = {
  apiBase: DEFAULT_API,
  token: localStorage.getItem('bo_token') || '',
  user: null, // { id, name, email, role, is_active }
  events: [],
  bookings: [],
  categories: null,
  eventsPage: 1,
  usersPage: 1,
  usersListAvailable: true,
  redirectAfterLogin: '',
};

const ROUTES = {
  login:     { public: true,  title: 'Sign in' },
  register:  { public: true,  title: 'Create account' },
  events:    { title: 'Events' },
  bookings:  { title: 'My bookings' },
  organizer: { title: 'Organizer desk', roles: ['organizer', 'admin'] },
  admin:     { title: 'Admin desk', roles: ['admin'] },
};

/* ---------------- DOM helpers ---------------- */

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function newKey(prefix) {
  return (crypto.randomUUID && crypto.randomUUID()) || `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function toast(message, kind) {
  const el = $('toast');
  el.textContent = message;
  el.className = 'toast is-visible' + (kind ? ` is-${kind}` : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.classList.remove('is-visible'); }, 3600);
}

function setMsg(id, text, kind) {
  const el = $(id);
  el.textContent = text || '';
  el.className = el.className.replace(/\s*is-(error|success)/g, '') + (kind ? ` is-${kind}` : '');
}

function setFieldError(input, message) {
  const err = $(`${input.id}Error`);
  if (err) err.textContent = message || '';
  input.setAttribute('aria-invalid', message ? 'true' : 'false');
}

function clearErrors(form) {
  form.querySelectorAll('input, select, textarea').forEach((i) => i.removeAttribute('aria-invalid'));
  form.querySelectorAll('.field-error').forEach((e) => { e.textContent = ''; });
}

// Disables a button and swaps its label while a request runs.
function setBusy(btn, busy) {
  if (!btn) return;
  if (busy) {
    btn.dataset.label = btn.textContent;
    if (btn.dataset.busyLabel) btn.textContent = btn.dataset.busyLabel;
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
  } else {
    if (btn.dataset.label) btn.textContent = btn.dataset.label;
    btn.disabled = false;
    btn.removeAttribute('aria-busy');
  }
}

async function withBusy(btn, fn) {
  setBusy(btn, true);
  try { return await fn(); } finally { setBusy(btn, false); }
}

function money(amount) {
  return `$${Number(amount).toFixed(2)}`;
}

function cents(amount) {
  return Math.round(Number(amount) * 100);
}

function fmtDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

function badge(value, prefix = '') {
  const v = String(value || '').toLowerCase().replace(/[^a-z_]/g, '');
  return `<span class="badge badge-${escapeHtml(v)}">${escapeHtml(prefix)}${escapeHtml(String(value || '').replace('_', ' '))}</span>`;
}

function skeletonRows(cols, count = 4) {
  const cells = Array.from({ length: cols }, () => '<td><span class="skeleton"></span></td>').join('');
  return Array.from({ length: count }, () => `<tr class="is-skeleton">${cells}</tr>`).join('');
}

function skeletonCards(count = 6) {
  const card = `<div class="event-card is-skeleton">
    <span class="skeleton is-tall"></span><span class="skeleton"></span>
    <span class="skeleton is-short"></span><span class="skeleton"></span></div>`;
  return card.repeat(count);
}

/* ---------------- API layer ---------------- */

async function api(method, path, body, extraHeaders) {
  const headers = { 'Content-Type': 'application/json', ...(extraHeaders || {}) };
  if (state.token) headers['Authorization'] = `Bearer ${state.token}`;

  let res;
  try {
    res = await fetch(state.apiBase.replace(/\/$/, '') + path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (_) {
    throw new Error('Cannot reach the server. Please make sure it is running.');
  }

  let data = null;
  try { data = await res.json(); } catch (_) { /* no body */ }

  if (!res.ok) {
    let msg = data?.error?.message || data?.detail || `Request failed (${res.status})`;
    if (data?.error?.details?.length) {
      msg += ' — ' + data.error.details.map((d) => `${d.field}: ${d.message}`).join('; ');
    }
    if (res.status === 401 && state.token && !path.startsWith('/auth/')) {
      signOut('Your session expired. Please sign in again.');
    }
    const err = new Error(msg);
    err.status = res.status;
    err.code = data?.error?.code;
    err.details = data?.error?.details;
    throw err;
  }
  return data;
}

/* ---------------- API status ---------------- */

async function checkApiHealth() {
  const dot = $('apiDot');
  const label = $('apiStatusText');
  if (!state.apiBase) {
    dot.className = 'dot';
    label.textContent = 'Offline';
    return;
  }
  try {
    const healthUrl = state.apiBase.replace(/\/api\/v1\/?$/, '') + '/health';
    const res = await fetch(healthUrl);
    if (res.ok) {
      dot.className = 'dot is-online';
      label.textContent = 'All systems online';
    } else {
      throw new Error('not ok');
    }
  } catch (_) {
    dot.className = 'dot is-offline';
    label.textContent = 'Server unreachable';
  }
}

/* ---------------- Modals ---------------- */

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
const modalStack = []; // { el, returnFocus, onClose }

function openModal(el, onClose) {
  modalStack.push({ el, returnFocus: document.activeElement, onClose });
  el.hidden = false;
  document.body.classList.add('modal-open');
  const target = el.querySelector('[data-autofocus]') || el.querySelector(FOCUSABLE);
  if (target) target.focus();
}

function closeModal(el) {
  const i = modalStack.findIndex((m) => m.el === el);
  if (i === -1) return;
  const [entry] = modalStack.splice(i, 1);
  el.hidden = true;
  if (!modalStack.length) document.body.classList.remove('modal-open');
  const back = entry.returnFocus;
  if (back && document.contains(back) && !back.hidden) back.focus();
  else { const h = document.querySelector('.screen.is-active h1'); if (h) h.focus({ preventScroll: true }); }
  if (entry.onClose) entry.onClose();
}

function closeAllModals() {
  [...modalStack].reverse().forEach((m) => closeModal(m.el));
}

document.querySelectorAll('.modal-backdrop').forEach((backdrop) => {
  let downOnBackdrop = false;
  backdrop.addEventListener('mousedown', (e) => { downOnBackdrop = e.target === backdrop; });
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop && downOnBackdrop) closeModal(backdrop);
  });
  backdrop.querySelectorAll('[data-close]').forEach((btn) => btn.addEventListener('click', () => closeModal(backdrop)));
});

document.addEventListener('keydown', (e) => {
  const top = modalStack[modalStack.length - 1];
  if (e.key === 'Escape') {
    if (top) { e.preventDefault(); closeModal(top.el); } else if (isDrawerOpen()) { closeDrawer(true); }
    return;
  }
  if (e.key !== 'Tab' || !top) return;
  const items = [...top.el.querySelectorAll(FOCUSABLE)].filter((n) => !n.hidden && n.offsetParent !== null);
  if (!items.length) { e.preventDefault(); return; }
  const first = items[0];
  const last = items[items.length - 1];
  if (e.shiftKey && (document.activeElement === first || !top.el.contains(document.activeElement))) {
    e.preventDefault(); last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault(); first.focus();
  }
});

function confirmDialog({ title, message, confirmLabel }) {
  return new Promise((resolve) => {
    const el = $('confirmModal');
    $('confirmTitle').textContent = title;
    $('confirmText').textContent = message;
    $('confirmYes').textContent = confirmLabel || 'Confirm';
    let answer = false;
    const yes = $('confirmYes');
    const onYes = () => { answer = true; closeModal(el); };
    yes.addEventListener('click', onYes, { once: true });
    openModal(el, () => { yes.removeEventListener('click', onYes); resolve(answer); });
  });
}

/* ---------------- Mobile drawer ---------------- */

const drawerMq = window.matchMedia('(max-width: 900px)');
function isDrawerOpen() { return $('rail').classList.contains('is-open'); }

function openDrawer() {
  $('rail').classList.add('is-open');
  $('scrim').hidden = false;
  $('menuBtn').setAttribute('aria-expanded', 'true');
  const first = $('rail').querySelector('.nav-item:not([hidden])');
  if (first) first.focus();
}

function closeDrawer(restoreFocus) {
  $('rail').classList.remove('is-open');
  $('scrim').hidden = true;
  $('menuBtn').setAttribute('aria-expanded', 'false');
  if (restoreFocus) $('menuBtn').focus();
}

$('menuBtn').addEventListener('click', () => (isDrawerOpen() ? closeDrawer(true) : openDrawer()));
$('scrim').addEventListener('click', () => closeDrawer(true));
drawerMq.addEventListener('change', () => closeDrawer(false));

/* ---------------- Session rendering ---------------- */

function renderSession() {
  const box = $('sessionBox');
  if (!state.user) {
    box.innerHTML = '';
  } else {
    const role = state.user.role;
    box.innerHTML = `
      <div class="session-card">
        <span class="session-name">${escapeHtml(state.user.name)}</span>
        <span class="session-email">${escapeHtml(state.user.email)}</span>
        <span class="role-pill ${escapeHtml(role)}">${escapeHtml(role)}</span>
        <button class="session-signout" id="signOutBtn" type="button">Sign out</button>
      </div>
    `;
    $('signOutBtn').addEventListener('click', () => signOut());
  }

  document.querySelectorAll('[data-requires-role]').forEach((el) => {
    const allowed = el.dataset.requiresRole.split(',');
    el.hidden = !(state.user && allowed.includes(state.user.role));
  });
}

function signOut(message) {
  state.token = '';
  state.user = null;
  state.events = [];
  state.bookings = [];
  localStorage.removeItem('bo_token');
  closeAllModals();
  closeDrawer(false);
  renderSession();
  redirect('login');
  toast(typeof message === 'string' ? message : 'Signed out.');
}

/* ---------------- Router ---------------- */

function currentRoute() {
  return location.hash.replace(/^#\/?/, '').split(/[/?]/)[0];
}

function redirect(name) {
  history.replaceState(null, '', `#/${name}`);
  route();
}

function route() {
  const name = currentRoute();
  const def = ROUTES[name];
  if (!def) return redirect(state.user ? 'events' : 'login');
  if (!state.user && !def.public) {
    state.redirectAfterLogin = name;
    return redirect('login');
  }
  if (state.user && def.public) return redirect('events');
  if (def.roles && !def.roles.includes(state.user.role)) {
    toast('You do not have access to that page.', 'error');
    return redirect('events');
  }
  renderRoute(name);
}

function renderRoute(name) {
  document.body.classList.toggle('is-auth', !!ROUTES[name].public);
  document.querySelectorAll('.screen').forEach((s) => s.classList.toggle('is-active', s.id === `screen-${name}`));
  document.querySelectorAll('.nav-item').forEach((a) => {
    if (a.dataset.route === name) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  document.title = `${ROUTES[name].title} — Box Office`;
  closeDrawer(false);
  window.scrollTo(0, 0);
  const heading = document.querySelector(`#screen-${name} h1`);
  if (heading) heading.focus({ preventScroll: true });

  if (name === 'events') { ensureCategories(); loadEvents(); }
  if (name === 'bookings') loadBookings();
  if (name === 'organizer') loadOrganizerDesk();
  if (name === 'admin') loadAdminDesk();
}

window.addEventListener('hashchange', route);

/* ---------------- Auth ---------------- */

document.querySelectorAll('[data-toggle-password]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const input = $(btn.dataset.togglePassword);
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    btn.textContent = show ? 'Hide' : 'Show';
    btn.setAttribute('aria-pressed', String(show));
    btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  });
});

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

async function startSession(email, password) {
  const data = await api('POST', '/auth/login', { email, password });
  state.token = data.access_token;
  localStorage.setItem('bo_token', state.token);
  await loadCurrentUser();
  const next = state.redirectAfterLogin;
  state.redirectAfterLogin = '';
  redirect(ROUTES[next] && !ROUTES[next].public ? next : 'events');
}

$('loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const email = $('loginEmail').value.trim();
  const password = $('loginPassword').value;
  clearErrors(e.target);
  setMsg('loginMsg', '');
  let ok = true;
  if (!email) { setFieldError($('loginEmail'), 'Enter your email.'); ok = false; }
  else if (!EMAIL_RE.test(email)) { setFieldError($('loginEmail'), 'Enter a valid email address.'); ok = false; }
  if (!password) { setFieldError($('loginPassword'), 'Enter your password.'); ok = false; }
  if (!ok) { e.target.querySelector('[aria-invalid="true"]').focus(); return; }

  await withBusy($('loginBtn'), async () => {
    try {
      await startSession(email, password);
      $('loginPassword').value = '';
      toast(`Welcome back, ${state.user.name}.`, 'success');
    } catch (err) {
      setMsg('loginMsg', err.message, 'error');
    }
  });
});

$('registerForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const name = $('regName').value.trim();
  const email = $('regEmail').value.trim();
  const password = $('regPassword').value;
  clearErrors(e.target);
  setMsg('registerMsg', '');
  let ok = true;
  if (name.length < 2) { setFieldError($('regName'), 'Enter your name (at least 2 characters).'); ok = false; }
  if (!email) { setFieldError($('regEmail'), 'Enter your email.'); ok = false; }
  else if (!EMAIL_RE.test(email)) { setFieldError($('regEmail'), 'Enter a valid email address.'); ok = false; }
  if (password.length < 8) { setFieldError($('regPassword'), 'Password must be at least 8 characters.'); ok = false; }
  if (!ok) { e.target.querySelector('[aria-invalid="true"]').focus(); return; }

  await withBusy($('registerBtn'), async () => {
    try {
      await api('POST', '/auth/register', { name, email, password });
    } catch (err) {
      const fieldMap = { name: 'regName', email: 'regEmail', password: 'regPassword' };
      let shown = false;
      (err.details || []).forEach((d) => {
        const key = String(d.field || '').split('.').pop();
        if (fieldMap[key]) { setFieldError($(fieldMap[key]), d.message); shown = true; }
      });
      setMsg('registerMsg', shown ? 'Please fix the highlighted fields.' : err.message, 'error');
      return;
    }
    try {
      await startSession(email, password); // auto-login after registering
      $('regPassword').value = '';
      toast(`Welcome, ${state.user.name}.`, 'success');
    } catch (err) {
      $('loginEmail').value = email;
      redirect('login');
      setMsg('loginMsg', 'Account created. Please sign in.', 'success');
    }
  });
});

async function loadCurrentUser() {
  state.user = await api('GET', '/users/me');
  renderSession();
}

/* ---------------- Categories ---------------- */

async function ensureCategories() {
  if (state.categories) return state.categories;
  try {
    state.categories = await api('GET', '/categories');
  } catch (err) {
    return [];
  }
  const filter = $('eventCategory');
  const current = filter.value;
  filter.innerHTML = '<option value="">All categories</option>'
    + state.categories.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)}</option>`).join('');
  filter.value = current;
  return state.categories;
}

/* ---------------- Events ---------------- */

let eventsRequest = 0;

function buildEventQuery() {
  const p = new URLSearchParams({ page: state.eventsPage, page_size: EVENTS_PAGE_SIZE });
  const q = $('eventSearch').value.trim();
  const city = $('eventCity').value.trim();
  const category = $('eventCategory').value;
  const price = $('eventPrice').value;
  if (q) p.set('q', q);
  if (city) p.set('city', city);
  if (category) p.set('category_id', category);
  if (price === 'free') p.set('max_price', '0');
  if (price === 'paid') p.set('min_price', '0.01');
  return p.toString();
}

async function loadEvents() {
  const id = ++eventsRequest;
  $('eventsGrid').innerHTML = skeletonCards();
  $('eventsGrid').setAttribute('aria-busy', 'true');
  $('eventsEmpty').hidden = true;
  $('eventsPager').hidden = true;
  try {
    const data = await api('GET', `/events?${buildEventQuery()}`);
    if (id !== eventsRequest) return; // a newer request superseded this one
    state.events = data.items || [];
    const pages = data.pages || Math.ceil((data.total || 0) / EVENTS_PAGE_SIZE);
    if (state.eventsPage > 1 && !state.events.length && pages >= 1) {
      state.eventsPage = pages;
      return loadEvents();
    }
    renderEvents();
    renderPager('eventsPager', { page: state.eventsPage, pages, total: data.total ?? state.events.length, noun: 'events' }, (p) => {
      state.eventsPage = p;
      loadEvents();
      $('screen-events').scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  } catch (err) {
    if (id !== eventsRequest) return;
    $('eventsGrid').innerHTML = '';
    $('eventsEmpty').textContent = 'Could not load events.';
    $('eventsEmpty').hidden = false;
    toast(err.message, 'error');
  } finally {
    if (id === eventsRequest) $('eventsGrid').removeAttribute('aria-busy');
  }
}

function eventCardHtml(ev) {
  const canManage = state.user && (state.user.id === ev.organizer_id || state.user.role === 'admin');
  const isAttendee = state.user && state.user.role === 'attendee';
  const canBook = isAttendee && ev.status === 'published' && !ev.sold_out;
  const free = Number(ev.price) === 0;
  const seatsClass = ev.sold_out ? 'is-out' : (ev.seats_available <= 5 ? 'is-low' : '');
  const seatsText = ev.sold_out ? 'Sold out' : `${ev.seats_available} of ${ev.capacity} seats left`;
  const where = ev.is_online ? 'Online' : (ev.city || 'Online');

  let actions = '';
  if (canBook) actions += `<button class="btn btn-primary btn-small" type="button" data-action="book" data-id="${escapeHtml(ev.id)}">Book</button>`;
  else if (isAttendee && ev.sold_out) actions += '<button class="btn btn-ghost btn-small" type="button" disabled>Sold out</button>';
  if (canManage && ev.status === 'draft') {
    actions += `<button class="btn btn-ghost btn-small" type="button" data-action="publish" data-id="${escapeHtml(ev.id)}">Publish</button>`;
  }

  return `
    <article class="event-card">
      <div class="event-card-top">
        <h3>${escapeHtml(ev.title)}</h3>
        ${badge(ev.status)}
      </div>
      <ul class="event-meta">
        <li><span class="meta-label">When</span><time datetime="${escapeHtml(ev.start_at)}">${escapeHtml(fmtDate(ev.start_at))}</time></li>
        <li><span class="meta-label">Where</span><span>${escapeHtml(where)}</span></li>
      </ul>
      <div class="event-card-foot">
        <div>
          <div class="event-price">${free ? 'Free' : escapeHtml(money(ev.price))}</div>
          <div class="event-seats ${seatsClass}">${escapeHtml(seatsText)}</div>
        </div>
        <div class="event-actions">${actions}</div>
      </div>
    </article>`;
}

function renderEvents() {
  const grid = $('eventsGrid');
  if (!state.events.length) {
    grid.innerHTML = '';
    $('eventsEmpty').textContent = 'No events match your filters.';
    $('eventsEmpty').hidden = false;
    return;
  }
  $('eventsEmpty').hidden = true;
  grid.innerHTML = state.events.map(eventCardHtml).join('');
}

function renderPager(id, { page, pages, total, noun }, onChange) {
  const nav = $(id);
  if (!pages || pages <= 1) { nav.hidden = true; nav.innerHTML = ''; return; }
  nav.hidden = false;
  nav.innerHTML = `
    <button class="btn btn-ghost btn-small" type="button" data-page="${escapeHtml(page - 1)}" ${page <= 1 ? 'disabled' : ''}>Previous</button>
    <span>Page ${escapeHtml(page)} of ${escapeHtml(pages)} · ${escapeHtml(total)} ${escapeHtml(noun)}</span>
    <button class="btn btn-ghost btn-small" type="button" data-page="${escapeHtml(page + 1)}" ${page >= pages ? 'disabled' : ''}>Next</button>`;
  nav.querySelectorAll('[data-page]').forEach((b) => b.addEventListener('click', () => onChange(Number(b.dataset.page))));
}

async function publishEvent(id, btn) {
  await withBusy(btn, async () => {
    try {
      await api('POST', `/events/${id}/publish`);
      toast('Event published.', 'success');
      refreshCurrentScreen();
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}

function refreshCurrentScreen() {
  const name = currentRoute();
  if (name === 'events') loadEvents();
  if (name === 'organizer') loadOrganizerDesk();
}

$('eventsGrid').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-action]');
  if (!btn) return;
  const ev = state.events.find((x) => String(x.id) === btn.dataset.id);
  if (!ev) return;
  if (btn.dataset.action === 'book') openBookModal(ev);
  if (btn.dataset.action === 'publish') publishEvent(ev.id, btn);
});

const reloadFromFirstPage = () => { state.eventsPage = 1; loadEvents(); };
const debouncedReload = debounce(reloadFromFirstPage, SEARCH_DEBOUNCE_MS);
$('eventSearch').addEventListener('input', debouncedReload);
$('eventCity').addEventListener('input', debouncedReload);
$('eventCategory').addEventListener('change', reloadFromFirstPage);
$('eventPrice').addEventListener('change', reloadFromFirstPage);
$('eventFilters').addEventListener('submit', (e) => { e.preventDefault(); reloadFromFirstPage(); });
$('eventRefreshBtn').addEventListener('click', loadEvents);

/* ---- New event modal ---- */

async function fillCategorySelect() {
  const sel = $('evCategoryId');
  setMsg('eventModalMsg', '');
  const cats = await ensureCategories();
  sel.innerHTML = cats.length
    ? cats.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)}</option>`).join('')
    : '<option value="">No categories yet (an admin must create one)</option>';
}

function openEventModal() {
  const form = $('eventForm');
  form.reset();
  clearErrors(form);
  setMsg('eventModalMsg', '');
  fillCategorySelect();
  openModal($('eventModal'));
}
$('newEventBtn').addEventListener('click', openEventModal);
$('organizerNewBtn').addEventListener('click', openEventModal);

$('eventForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const toIso = (val) => (val ? new Date(val).toISOString() : null);
  const online = $('evOnlineUrl').value.trim();
  const payload = {
    title: $('evTitle').value.trim(),
    description: $('evDescription').value.trim(),
    category_id: Number($('evCategoryId').value),
    is_online: !!online,
    online_url: online || null,
    venue: online ? null : ($('evVenue').value.trim() || null),
    city: online ? null : ($('evCity').value.trim() || null),
    start_at: toIso($('evStart').value),
    end_at: toIso($('evEnd').value),
    registration_deadline: toIso($('evDeadline').value),
    capacity: Number($('evCapacity').value),
    price: $('evPrice').value.trim(),
  };
  if (!payload.title || !payload.category_id || !payload.start_at || !payload.end_at || !payload.registration_deadline) {
    setMsg('eventModalMsg', 'Fill in title, category, and all three dates.', 'error');
    return;
  }
  if (!payload.is_online && !(payload.venue && payload.city)) {
    setMsg('eventModalMsg', 'Enter a venue and city, or an online URL.', 'error');
    return;
  }
  if (new Date(payload.end_at) <= new Date(payload.start_at)) {
    setMsg('eventModalMsg', 'The event must end after it starts.', 'error');
    return;
  }
  if (!Number.isInteger(payload.capacity) || payload.capacity < 1) {
    setMsg('eventModalMsg', 'Capacity must be a whole number of at least 1.', 'error');
    return;
  }
  if (!/^\d+(\.\d{1,2})?$/.test(payload.price)) {
    setMsg('eventModalMsg', 'Price must be a number such as 0.00 or 25.50.', 'error');
    return;
  }

  await withBusy($('eventModalSave'), async () => {
    try {
      await api('POST', '/events', payload);
      closeModal($('eventModal'));
      toast('Draft event created. Publish it from the Organizer desk.', 'success');
      refreshCurrentScreen();
    } catch (err) {
      setMsg('eventModalMsg', err.message, 'error');
    }
  });
});

/* ---- Book modal ---- */

let bookEvent = null;
let bookKey = null;
let bookCoupon = null; // { code, discount, total } once validated by the server

function bookQuantity() {
  const raw = $('bookQty').value.trim();
  const n = Number(raw);
  return raw !== '' && Number.isInteger(n) ? n : NaN;
}

function updateBookTotals() {
  const qty = bookQuantity();
  const unit = cents(bookEvent.price);
  const subtotal = Number.isNaN(qty) ? 0 : unit * qty;
  const discount = bookCoupon ? Math.min(cents(bookCoupon.discount), subtotal) : 0;
  $('bookSubtotal').textContent = money(subtotal / 100);
  $('bookDiscount').textContent = `−${money(discount / 100)}`;
  $('bookDiscountRow').hidden = !bookCoupon;
  $('bookTotal').textContent = money((subtotal - discount) / 100);
}

function resetCouponResult() {
  bookCoupon = null;
  setMsg('bookCouponMsg', '');
  updateBookTotals();
}

function openBookModal(ev) {
  bookEvent = ev;
  bookKey = newKey('bk');
  bookCoupon = null;
  clearErrors($('bookForm'));
  $('bookModalTitle').textContent = `Book seats — ${ev.title}`;
  $('bookInfo').textContent = `${fmtDate(ev.start_at)} · ${Number(ev.price) === 0 ? 'Free' : `${money(ev.price)} per seat`}`;
  $('bookQty').max = String(ev.seats_available);
  $('bookQty').value = 1;
  $('bookQtyHint').textContent = `Up to ${ev.seats_available} seat${ev.seats_available === 1 ? '' : 's'} available.`;
  $('bookCoupon').value = '';
  setMsg('bookCouponMsg', '');
  setMsg('bookModalMsg', '');
  updateBookTotals();
  openModal($('bookModal'));
}

function validateBookQty() {
  const qty = bookQuantity();
  const max = bookEvent.seats_available;
  let msg = '';
  if (Number.isNaN(qty) || qty < 1) msg = 'Enter a whole number of seats (at least 1).';
  else if (qty > max) msg = `Only ${max} seat${max === 1 ? ' is' : 's are'} available.`;
  setFieldError($('bookQty'), msg);
  return !msg;
}

$('bookQty').addEventListener('input', () => {
  bookKey = newKey('bk');
  if (bookCoupon) resetCouponResult();
  setFieldError($('bookQty'), '');
  updateBookTotals();
});

$('bookCoupon').addEventListener('input', () => {
  bookKey = newKey('bk');
  if (bookCoupon) resetCouponResult(); else setMsg('bookCouponMsg', '');
});

$('bookCouponBtn').addEventListener('click', async () => {
  const code = $('bookCoupon').value.trim();
  if (!code) { setMsg('bookCouponMsg', 'Enter a coupon code first.', 'error'); return; }
  if (!validateBookQty()) return;
  await withBusy($('bookCouponBtn'), async () => {
    try {
      const res = await api('POST', '/coupons/validate', { code, event_id: bookEvent.id, quantity: bookQuantity() });
      bookCoupon = { code: res.code, discount: res.discount, total: res.total };
      setMsg('bookCouponMsg', `Coupon ${res.code} applied: you save ${money(res.discount)}.`, 'success');
      updateBookTotals();
    } catch (err) {
      bookCoupon = null;
      setMsg('bookCouponMsg', err.message, 'error');
      updateBookTotals();
    }
  });
});

$('bookForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setMsg('bookModalMsg', '');
  if (!validateBookQty()) { $('bookQty').focus(); return; }
  const coupon = $('bookCoupon').value.trim();
  const payload = { quantity: bookQuantity(), coupon_code: coupon || null };
  const eventId = bookEvent.id;
  await withBusy($('bookModalSave'), async () => {
    try {
      const booking = await api('POST', `/events/${eventId}/bookings`, payload, { 'Idempotency-Key': bookKey });
      closeModal($('bookModal'));
      toast(booking?.status === 'confirmed'
        ? 'Booking confirmed.'
        : 'Seat reserved. Pay from My bookings to confirm.', 'success');
      loadEvents();
    } catch (err) {
      setMsg('bookModalMsg', err.message, 'error');
    }
  });
});

/* ---------------- Bookings ---------------- */

async function loadBookings() {
  const tbody = $('bookingsTable').querySelector('tbody');
  tbody.innerHTML = skeletonRows(7);
  $('bookingsEmpty').hidden = true;
  try {
    const data = await api('GET', '/bookings/me?page_size=50');
    state.bookings = data.items || [];
    renderBookings();
  } catch (err) {
    tbody.innerHTML = '';
    toast(err.message, 'error');
  }
}

function renderBookings() {
  const tbody = $('bookingsTable').querySelector('tbody');
  const empty = $('bookingsEmpty');
  tbody.innerHTML = '';

  if (!state.bookings.length) {
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  tbody.innerHTML = state.bookings.map((b) => {
    let actions = '';
    if (b.status === 'pending' && b.payment_status === 'unpaid') {
      actions += `<button class="btn btn-primary btn-small" type="button" data-action="pay" data-ref="${escapeHtml(b.reference)}">Pay</button>`;
    }
    if (b.status === 'pending' || b.status === 'confirmed') {
      actions += `<button class="btn btn-danger btn-small" type="button" data-action="cancel" data-ref="${escapeHtml(b.reference)}">Cancel</button>`;
    }
    return `
      <tr>
        <td class="cell-muted" data-label="Reference">${escapeHtml(b.reference)}</td>
        <td data-label="Event"><strong>${escapeHtml(b.event_title)}</strong></td>
        <td class="cell-num" data-label="Qty">${escapeHtml(b.quantity)}</td>
        <td class="cell-num" data-label="Total">${escapeHtml(money(b.total))}</td>
        <td data-label="Status">${badge(b.status)}</td>
        <td data-label="Payment">${badge(b.payment_status)}</td>
        <td class="row-actions">${actions}</td>
      </tr>`;
  }).join('');
}

$('bookingsTable').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-action]');
  if (!btn) return;
  const booking = state.bookings.find((b) => b.reference === btn.dataset.ref);
  if (!booking) return;
  if (btn.dataset.action === 'pay') openPayModal(booking);
  if (btn.dataset.action === 'cancel') cancelBooking(booking, btn);
});

/* ---- Pay modal ---- */

// DEMO ONLY: card fields are never sent anywhere; a fixed test token simulates a successful charge.
const DEMO_PAYMENT_TOKEN = 'tok_success';

let payBooking = null;
let payKey = null;

function openPayModal(booking) {
  payBooking = booking;
  payKey = newKey('pay');
  const form = $('payForm');
  form.reset();
  clearErrors(form);
  setMsg('payMsg', '');
  $('payInfo').textContent = `${booking.event_title} · ${booking.reference} · ${money(booking.total)}`;
  $('paySubmit').textContent = `Pay ${money(booking.total)}`;
  openModal($('payModal'), () => form.reset()); // never keep card input around
}

$('payNumber').addEventListener('input', (e) => {
  const digits = e.target.value.replace(/\D/g, '').slice(0, 19);
  e.target.value = digits.replace(/(.{4})/g, '$1 ').trim();
});
$('payExpiry').addEventListener('input', (e) => {
  const digits = e.target.value.replace(/\D/g, '').slice(0, 4);
  e.target.value = digits.length > 2 ? `${digits.slice(0, 2)}/${digits.slice(2)}` : digits;
});
$('payCvc').addEventListener('input', (e) => { e.target.value = e.target.value.replace(/\D/g, '').slice(0, 4); });

$('payForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  clearErrors(e.target);
  setMsg('payMsg', '');
  const number = $('payNumber').value.replace(/\D/g, '');
  const [mm, yy] = $('payExpiry').value.split('/');
  let ok = true;
  if (!$('payName').value.trim()) { setFieldError($('payName'), 'Enter the name on the card.'); ok = false; }
  if (number.length < 13 || number.length > 19) { setFieldError($('payNumber'), 'Enter a valid card number.'); ok = false; }
  if (!(Number(mm) >= 1 && Number(mm) <= 12 && yy && yy.length === 2)) { setFieldError($('payExpiry'), 'Use MM/YY.'); ok = false; }
  if ($('payCvc').value.length < 3) { setFieldError($('payCvc'), '3 or 4 digits.'); ok = false; }
  if (!ok) { e.target.querySelector('[aria-invalid="true"]').focus(); return; }

  const reference = payBooking.reference;
  await withBusy($('paySubmit'), async () => {
    try {
      await api('POST', `/bookings/${reference}/payments`, { payment_token: DEMO_PAYMENT_TOKEN }, { 'Idempotency-Key': payKey });
      closeModal($('payModal'));
      toast('Payment successful — booking confirmed.', 'success');
      loadBookings();
    } catch (err) {
      if (err.status) payKey = newKey('pay'); // the server answered: a retry is a new attempt
      setMsg('payMsg', err.message, 'error');
    }
  });
});

async function cancelBooking(booking, btn) {
  const yes = await confirmDialog({
    title: 'Cancel this booking?',
    message: `${booking.event_title} (${booking.reference}) will be cancelled. This cannot be undone.`,
    confirmLabel: 'Cancel booking',
  });
  if (!yes) return;
  await withBusy(btn, async () => {
    try {
      await api('POST', `/bookings/${booking.reference}/cancel`);
      toast('Booking cancelled.', 'success');
      loadBookings();
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}

$('bookingsRefreshBtn').addEventListener('click', loadBookings);

/* ---------------- Organizer desk ---------------- */

function renderStats(containerId, stats) {
  $(containerId).innerHTML = stats.map((s) => `
    <div class="stat">
      <span class="stat-value">${escapeHtml(s.value)}</span>
      <span class="stat-label">${escapeHtml(s.label)}</span>
    </div>
  `).join('');
}

function skeletonStats(containerId) {
  $(containerId).innerHTML = Array.from({ length: 4 }, () => `
    <div class="stat"><span class="skeleton is-tall"></span><span class="skeleton is-short"></span></div>`).join('');
}

let organizerRequest = 0;

async function loadOrganizerDesk() {
  const id = ++organizerRequest;
  const tbody = $('organizerEventsTable').querySelector('tbody');
  skeletonStats('organizerStats');
  tbody.innerHTML = skeletonRows(4);
  $('organizerEmpty').hidden = true;
  const status = $('organizerStatus').value;
  try {
    const data = await api('GET', '/organizer/dashboard');
    if (id !== organizerRequest) return;
    renderStats('organizerStats', [
      { label: 'Registrations', value: data.summary?.registrations ?? data.registrations ?? 0 },
      { label: 'Confirmed seats', value: data.summary?.confirmed_seats ?? data.confirmed_seats ?? 0 },
      { label: 'Cancellations', value: data.summary?.cancelled_bookings ?? data.cancelled_bookings ?? 0 },
      { label: 'Revenue', value: money(data.summary?.revenue ?? data.revenue ?? 0) },
    ]);

    const query = new URLSearchParams({ page_size: 50 });
    if (status) query.set('status', status);
    const eventsData = await api('GET', `/organizer/events?${query}`);
    if (id !== organizerRequest) return;
    // Filter again client-side so the dropdown works even if the server ignores the parameter.
    const items = (eventsData.items || []).filter((ev) => !status || ev.status === status);
    state.organizerEvents = items;
    $('organizerEmpty').hidden = items.length > 0;
    tbody.innerHTML = items.map((ev) => `
      <tr>
        <td data-label="Title"><strong>${escapeHtml(ev.title)}</strong></td>
        <td data-label="Status">${badge(ev.status)}</td>
        <td class="cell-num" data-label="Seats">${escapeHtml(ev.seats_available)}/${escapeHtml(ev.capacity)}</td>
        <td class="row-actions">${ev.status === 'draft'
          ? `<button class="btn btn-primary btn-small" type="button" data-action="publish" data-id="${escapeHtml(ev.id)}">Publish</button>`
          : ''}</td>
      </tr>`).join('');
  } catch (err) {
    if (id !== organizerRequest) return;
    tbody.innerHTML = '';
    $('organizerStats').innerHTML = '';
    toast(err.message, 'error');
  }
}

$('organizerEventsTable').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-action="publish"]');
  if (btn) publishEvent(btn.dataset.id, btn);
});
$('organizerStatus').addEventListener('change', loadOrganizerDesk);

/* ---------------- Admin desk ---------------- */

async function loadAdminDesk() {
  skeletonStats('adminStats');
  loadUsers();
  try {
    const data = await api('GET', '/admin/reports/summary');
    const confirmedSeats = data.seats_by_booking_status?.confirmed ?? 0;
    const cancelledBookings = data.bookings_by_status?.cancelled ?? 0;
    const totalUsers = Object.values(data.users_by_role || {}).reduce((a, b) => a + b, 0);

    renderStats('adminStats', [
      { label: 'Total users', value: totalUsers },
      { label: 'Confirmed seats', value: confirmedSeats },
      { label: 'Cancelled bookings', value: cancelledBookings },
      { label: 'Net revenue', value: money(data.net_revenue ?? 0) },
    ]);
  } catch (err) {
    $('adminStats').innerHTML = '';
    toast(err.message, 'error');
  }
}

let usersRequest = 0;

async function loadUsers() {
  const id = ++usersRequest;
  const tbody = $('usersTable').querySelector('tbody');
  tbody.innerHTML = skeletonRows(4);
  $('usersEmpty').hidden = true;
  $('usersPager').hidden = true;
  const query = new URLSearchParams({ page: state.usersPage, page_size: USERS_PAGE_SIZE });
  const q = $('userSearch').value.trim();
  if (q) query.set('q', q);
  try {
    const data = await api('GET', `/admin/users?${query}`);
    if (id !== usersRequest) return;
    setUsersListAvailable(true);
    const users = Array.isArray(data) ? data : (data.items || []);
    $('usersEmpty').hidden = users.length > 0;
    tbody.innerHTML = users.map((u) => {
      const self = state.user && u.id === state.user.id;
      const options = ['attendee', 'organizer', 'admin']
        .map((r) => `<option value="${r}" ${u.role === r ? 'selected' : ''}>${r.charAt(0).toUpperCase() + r.slice(1)}</option>`).join('');
      return `
        <tr>
          <td class="cell-muted cell-num" data-label="ID">${escapeHtml(u.id)}</td>
          <td data-label="Name"><strong>${escapeHtml(u.name)}</strong></td>
          <td class="cell-muted" data-label="Email">${escapeHtml(u.email)}</td>
          <td data-label="Role">
            <select data-user-id="${escapeHtml(u.id)}" data-current="${escapeHtml(u.role)}"
              aria-label="Role for ${escapeHtml(u.name)}" ${self ? 'disabled title="You cannot change your own role"' : ''}>${options}</select>
          </td>
        </tr>`;
    }).join('');
    const pages = data.pages || (data.total ? Math.ceil(data.total / USERS_PAGE_SIZE) : 1);
    renderPager('usersPager', { page: state.usersPage, pages, total: data.total ?? users.length, noun: 'users' }, (p) => {
      state.usersPage = p;
      loadUsers();
    });
  } catch (err) {
    if (id !== usersRequest) return;
    tbody.innerHTML = '';
    if (err.status === 404 || err.status === 405) {
      // TODO backend: users list endpoint (GET /admin/users) is missing; fall back to promote-by-ID.
      setUsersListAvailable(false);
      return;
    }
    toast(err.message, 'error');
  }
}

function setUsersListAvailable(available) {
  state.usersListAvailable = available;
  $('usersPanel').hidden = !available;
  $('promotePanel').hidden = available;
}

$('usersTable').addEventListener('change', async (e) => {
  const select = e.target.closest('select[data-user-id]');
  if (!select) return;
  const previous = select.dataset.current;
  const role = select.value;
  select.disabled = true;
  try {
    await api('PATCH', `/admin/users/${select.dataset.userId}`, { role });
    select.dataset.current = role;
    toast('Role updated.', 'success');
  } catch (err) {
    select.value = previous;
    toast(err.message, 'error');
  } finally {
    select.disabled = false;
    select.focus();
  }
});

$('userSearch').addEventListener('input', debounce(() => { state.usersPage = 1; loadUsers(); }, SEARCH_DEBOUNCE_MS));

$('promoteForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  clearErrors(e.target);
  const userId = Number($('promoteUserId').value);
  const role = $('promoteRole').value;
  if (!Number.isInteger(userId) || userId < 1) {
    setFieldError($('promoteUserId'), 'Enter a user ID.');
    $('promoteUserId').focus();
    return;
  }
  await withBusy($('promoteBtn'), async () => {
    try {
      await api('PATCH', `/admin/users/${userId}`, { role });
      setMsg('promoteMsg', `User ${userId} is now ${role}.`, 'success');
      toast('Role updated.', 'success');
    } catch (err) {
      setMsg('promoteMsg', err.message, 'error');
    }
  });
});

$('categoryForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  clearErrors(e.target);
  const name = $('categoryName').value.trim();
  if (!name) {
    setFieldError($('categoryName'), 'Enter a category name.');
    $('categoryName').focus();
    return;
  }
  await withBusy($('categoryBtn'), async () => {
    try {
      await api('POST', '/categories', { name });
      setMsg('categoryMsg', `Category "${name}" created.`, 'success');
      $('categoryName').value = '';
      state.categories = null; // reload on next use
      toast('Category created.', 'success');
    } catch (err) {
      setMsg('categoryMsg', err.message, 'error');
    }
  });
});

/* ---------------- Boot ---------------- */

(async function boot() {
  if (state.token) document.body.classList.remove('is-auth'); // avoid a login-layout flash on refresh
  checkApiHealth();
  if (state.token) {
    try {
      await loadCurrentUser();
    } catch (_) {
      state.token = '';
      localStorage.removeItem('bo_token');
    }
  }
  renderSession();
  route();
})();