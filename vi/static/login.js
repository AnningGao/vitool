// The sign-in form.
//
// The batch size lives here because taking work is part of signing in: an
// inspector says who they are and how much they intend to do, and the pool
// hands out exactly that much. Nothing is allocated before this moment.

const el = (id) => document.getElementById(id);

function showError(message) {
  const box = el('error');
  box.textContent = message;
  box.classList.add('shown');
}

// The defaults are project policy, so they are fetched rather than hard-coded.
// This endpoint needs no session — it is the only thing on the page that could
// be read before signing in.
async function loadDefaults() {
  try {
    const response = await fetch('/api/batch-defaults');
    if (!response.ok) return;
    const { size, max, project } = await response.json();
    el('batch').value = size;
    el('batch').max = max;
    el('batch-hint').textContent =
      `How many to take now, up to ${max}. You can take more later.`;
    if (project) el('project').textContent = `Sign in to inspect ${project}.`;
  } catch {
    el('batch').value = 20;
  }
}

el('login').addEventListener('submit', async (event) => {
  event.preventDefault();
  el('error').classList.remove('shown');
  el('submit').disabled = true;
  try {
    const response = await fetch('/api/login', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        name: el('name').value.trim(),
        password: el('password').value,
        batch_size: Number(el('batch').value) || undefined,
      }),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      showError(body.detail || 'Sign-in failed.');
      el('password').value = '';
      el('password').focus();
      return;
    }
    const { batch } = await response.json();
    if (batch.size === 0) {
      // Signing in with nothing to do is not a failure, but it must not look
      // like the inspection page is broken.
      showError('There is no work available to you right now — every source is '
        + 'either finished or held by somebody else. Try again later.');
      return;
    }
    window.location.href = '/';
  } catch (err) {
    showError(String(err.message || err));
  } finally {
    el('submit').disabled = false;
  }
});

loadDefaults();
