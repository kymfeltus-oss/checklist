(() => {
  'use strict';

  const dialog = document.getElementById('messages-section');
  const launcher = document.getElementById('chat-launcher');
  const preview = document.getElementById('chat-preview');
  const badge = document.getElementById('chat-unread');
  const unreadLabel = document.getElementById('chat-unread-label');
  const minimize = document.getElementById('chat-minimize');
  const connection = document.getElementById('chat-connection');
  const search = document.getElementById('chat-query');
  const clear = document.getElementById('chat-clear');
  const history = document.getElementById('chat-history');
  const older = document.getElementById('chat-older');
  const empty = document.getElementById('chat-empty');
  const messages = document.getElementById('messages');
  const results = document.getElementById('chat-results');
  const jump = document.getElementById('chat-jump');
  const jumpRow = document.getElementById('chat-jump-row');
  const form = document.getElementById('chat-composer');
  const draft = document.getElementById('chat-draft');
  const send = document.getElementById('chat-send');
  const status = document.getElementById('chat-status');
  const mobile = window.matchMedia('(max-width: 880px)');
  const dateFormat = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short'});

  let focusReturn = launcher;
  let role;
  let readThrough = '0';
  let previewId = '0';
  let threadLoaded = false;
  let threadTail = '0';
  let threadBefore = null;
  let threadScrollTop = 0;
  let threadFollowsLatest = true;
  let moreNewMessages = false;
  let newBelow = false;
  let loadingOlder = false;
  let refreshInFlight = false;
  let refreshQueued = false;
  let sending = false;
  let query = '';
  let searchVersion = 0;
  let searchTimer;
  let searchBefore = null;
  let searchScrollTop = null;
  let searching = false;
  let searchFailed = false;
  let threadFailed = false;

  const storageKey = () => 'feltus:chat:read-through:' + role;
  const validCursor = value => typeof value === 'string' && /^(0|[1-9][0-9]{0,18})$/.test(value)
    && BigInt(value) <= 9223372036854775807n;
  const newer = (a, b) => BigInt(a) > BigInt(b);
  const atBottom = () => history.scrollHeight - history.scrollTop - history.clientHeight <= 40;
  const scrollToBottom = () => { history.scrollTop = history.scrollHeight; };
  const setStatus = text => { status.textContent = text; };

  function pageRequest(options) {
    return api('/api/messages?' + new URLSearchParams(options).toString());
  }

  function renderUnread(count) {
    const label = count >= 100 ? '99+' : String(count);
    badge.textContent = label;
    badge.hidden = count === 0;
    unreadLabel.textContent = count ? label + (count === 1 ? ' unread message' : ' unread messages') : '';
  }

  function updatePreview(message) {
    if (!message) {
      if (previewId === '0') preview.textContent = 'No messages yet';
      return;
    }
    if (!newer(message.id, previewId)) return;
    previewId = message.id;
    preview.textContent = (message.role === role ? 'You: ' : '') + message.text.replace(/\s+/g, ' ');
  }

  function messageNodes(items) {
    const fragment = document.createDocumentFragment();
    for (const message of items) {
      const bubble = document.createElement('article');
      bubble.className = 'chat-message' + (message.role === role ? ' is-own' : '');
      bubble.dataset.messageId = message.id;
      const metadata = document.createElement('div');
      metadata.className = 'chat-message-meta';
      const sender = document.createElement('strong');
      sender.textContent = message.role === 'owner' ? 'FELTUS LABS' : 'M.R.-Gen-C Psychiatry';
      const time = document.createElement('time');
      const date = new Date(message.time);
      time.dateTime = message.time || '';
      time.textContent = Number.isNaN(date.valueOf()) ? (message.time || '') : dateFormat.format(date);
      metadata.append(sender, time);
      const text = document.createElement('p');
      text.textContent = message.text;
      bubble.append(metadata, text);
      fragment.append(bubble);
    }
    return fragment;
  }

  function renderHistoryState() {
    const inSearch = Boolean(query);
    history.setAttribute('aria-label', inSearch ? 'Message search results' : 'Message history');
    messages.hidden = inSearch;
    results.hidden = !inSearch;
    const before = inSearch ? searchBefore : threadBefore;
    const canRetry = inSearch ? searchFailed : threadFailed && !threadLoaded;
    older.hidden = !before && !canRetry;
    older.disabled = inSearch ? searching : loadingOlder;
    older.textContent = canRetry ? 'Retry' : inSearch ? 'Search older messages' : 'Load older messages';
    const list = inSearch ? results : messages;
    empty.hidden = list.childElementCount > 0;
    if (!empty.hidden) {
      if (inSearch) {
        empty.textContent = searching ? 'Searching messages…' : searchFailed ? 'Search unavailable.' : 'No matching messages.';
      } else {
        empty.textContent = threadLoaded ? 'No messages yet.' : threadFailed ? 'Messages unavailable.' : 'Loading messages…';
      }
    }
    jumpRow.hidden = inSearch || !newBelow;
  }

  function markRead() {
    if (!dialog.open || query || document.hidden || !threadLoaded || !atBottom() || moreNewMessages
        || newer(previewId, threadTail)) return;
    if (newer(threadTail, readThrough)) {
      readThrough = threadTail;
      try { localStorage.setItem(storageKey(), readThrough); } catch {}
    }
    renderUnread(0);
  }

  async function refresh() {
    if (refreshInFlight) {
      refreshQueued = true;
      return;
    }
    refreshInFlight = true;
    const showThread = dialog.open && !query;
    const initial = showThread && !threadLoaded;
    const cursor = readThrough;
    const options = {limit: showThread ? 40 : 1, read_after: cursor};
    if (showThread && !initial) options.after = threadTail;
    try {
      const page = await pageRequest(options);
      if (!role) {
        role = page.role;
        try {
          const stored = localStorage.getItem(storageKey());
          if (validCursor(stored)) readThrough = stored;
        } catch {}
        if (cursor !== readThrough) refreshQueued = true;
      }
      if (cursor === readThrough) renderUnread(page.unread_count);
      connection.textContent = page.email_notifications_available ? 'Message email alerts active' : 'Message email alerts inactive';
      updatePreview(page.messages.at(-1));

      if (showThread) {
        const visible = dialog.open && !query;
        const follow = visible && (initial || atBottom());
        if (page.messages.length) {
          messages.append(messageNodes(page.messages));
          threadTail = page.messages.at(-1).id;
          if (!follow && !initial) newBelow = true;
        }
        if (initial) threadBefore = page.next_before;
        threadLoaded = true;
        threadFailed = false;
        moreNewMessages = Boolean(page.next_after);
        if (visible) {
          renderHistoryState();
          if (follow) scrollToBottom();
          markRead();
          if (moreNewMessages) refreshQueued = true;
        }
      } else if (dialog.open && !query) {
        refreshQueued = true;
      }
    } catch {
      connection.textContent = 'Connection unavailable';
      if (!threadLoaded) {
        threadFailed = showThread;
        if (previewId === '0') preview.textContent = 'Messages unavailable';
      }
      renderHistoryState();
    } finally {
      refreshInFlight = false;
      if (refreshQueued) {
        refreshQueued = false;
        void refresh();
      }
    }
  }

  function prepend(list, items, visible) {
    const oldTop = history.scrollTop;
    const oldHeight = history.scrollHeight;
    list.prepend(messageNodes(items));
    if (!visible) return;
    renderHistoryState();
    history.scrollTop = oldTop + history.scrollHeight - oldHeight;
    if (older.hidden && document.activeElement === older) history.focus({preventScroll: true});
  }

  async function loadOlder() {
    if (!threadBefore || loadingOlder) return;
    loadingOlder = true;
    renderHistoryState();
    try {
      const page = await pageRequest({before: threadBefore, limit: 40});
      threadBefore = page.next_before;
      prepend(messages, page.messages, dialog.open && !query);
    } catch {
      setStatus('Older messages could not be loaded. Try again.');
    } finally {
      loadingOlder = false;
      renderHistoryState();
    }
  }

  async function searchHistory(version, term, before = null) {
    searching = true;
    searchFailed = false;
    renderHistoryState();
    let cursor = before;
    try {
      let page;
      do {
        page = await api('/api/messages/search', {query: term, before: cursor});
        if (version !== searchVersion) return;
        cursor = page.next_before;
      } while (!page.messages.length && cursor);
      searchBefore = cursor;
      prepend(results, page.messages, dialog.open && Boolean(query));
      if (!before) {
        searchScrollTop = null;
        if (dialog.open) scrollToBottom();
      }
      setStatus('');
    } catch {
      if (version !== searchVersion) return;
      searchFailed = true;
      setStatus('Search could not be completed. Try again.');
    } finally {
      if (version === searchVersion) {
        searching = false;
        renderHistoryState();
      }
    }
  }

  function applySearch() {
    const term = search.value.trim();
    if (term === query) return;
    if (!query) {
      threadScrollTop = history.scrollTop;
      threadFollowsLatest = atBottom();
    }
    query = term;
    clear.hidden = !search.value;
    window.clearTimeout(searchTimer);
    const version = ++searchVersion;
    searchBefore = null;
    searchScrollTop = null;
    searchFailed = false;
    searching = Boolean(term);
    results.replaceChildren();
    setStatus('');
    renderHistoryState();
    if (term) {
      searchTimer = window.setTimeout(() => { void searchHistory(version, term); }, 275);
    } else {
      if (threadFollowsLatest) scrollToBottom();
      else history.scrollTop = threadScrollTop;
      void refresh();
    }
  }

  function openChat() {
    if (dialog.open) return;
    focusReturn = document.activeElement instanceof HTMLElement && document.activeElement !== document.body
      ? document.activeElement : launcher;
    if (mobile.matches) dialog.showModal();
    else dialog.show();
    launcher.hidden = true;
    launcher.setAttribute('aria-expanded', 'true');
    renderHistoryState();
    if (query && searchScrollTop !== null) history.scrollTop = searchScrollTop;
    else if (query) scrollToBottom();
    else if (threadFollowsLatest) scrollToBottom();
    else history.scrollTop = threadScrollTop;
    minimize.focus({preventScroll: true});
    void refresh();
  }

  function closeChat() {
    if (!dialog.open) return;
    if (query) searchScrollTop = history.scrollTop;
    else {
      threadScrollTop = history.scrollTop;
      threadFollowsLatest = atBottom();
    }
    dialog.close();
    launcher.hidden = false;
    launcher.setAttribute('aria-expanded', 'false');
    if (window.location.hash === '#messages-section') window.history.replaceState(null, '', window.location.pathname + window.location.search);
    (focusReturn.isConnected ? focusReturn : launcher).focus({preventScroll: true});
  }

  launcher.addEventListener('click', openChat);
  minimize.addEventListener('click', closeChat);
  document.addEventListener('feltus:open-chat', openChat);
  dialog.addEventListener('cancel', event => { event.preventDefault(); closeChat(); });
  dialog.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeChat();
    }
  });
  search.addEventListener('input', () => {
    clear.hidden = !search.value;
    applySearch();
  });
  clear.addEventListener('click', () => {
    search.value = '';
    clear.hidden = true;
    applySearch();
    search.focus();
  });
  older.addEventListener('click', () => {
    setStatus('');
    if (query) void searchHistory(searchVersion, query, searchBefore);
    else if (threadBefore) void loadOlder();
    else void refresh();
  });
  jump.addEventListener('click', () => {
    scrollToBottom();
    newBelow = false;
    renderHistoryState();
    history.focus({preventScroll: true});
    markRead();
  });
  history.addEventListener('scroll', () => {
    if (dialog.open && !query && atBottom()) {
      newBelow = false;
      jumpRow.hidden = true;
      markRead();
    }
  });

  function updateSend() {
    send.disabled = sending || !draft.value.trim();
  }

  draft.addEventListener('input', updateSend);
  draft.addEventListener('keydown', event => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !send.disabled) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const value = draft.value;
    const text = value.trim();
    if (!text || sending) return;
    sending = true;
    updateSend();
    setStatus('Sending…');
    try {
      await api('/api/messages', {text});
      if (draft.value === value) draft.value = '';
      setStatus('Message sent.');
      void refresh();
    } catch {
      setStatus('Message could not be sent. Your draft is still here.');
    } finally {
      sending = false;
      updateSend();
    }
  });

  window.addEventListener('storage', event => {
    if (!role || event.key !== storageKey() || !validCursor(event.newValue) || !newer(event.newValue, readThrough)) return;
    readThrough = event.newValue;
    void refresh();
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) void refresh();
  });
  function fitMobileSheet() {
    const viewport = window.visualViewport;
    if (!viewport || !mobile.matches) return;
    const keyboardInset = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
    dialog.style.setProperty('--chat-keyboard-inset', keyboardInset + 'px');
    dialog.style.setProperty('--chat-visible-height', viewport.height + 'px');
  }
  window.visualViewport?.addEventListener('resize', fitMobileSheet);
  window.visualViewport?.addEventListener('scroll', fitMobileSheet);
  fitMobileSheet();
  window.addEventListener('hashchange', () => {
    if (window.location.hash === '#messages-section') openChat();
  });
  if (window.location.hash === '#messages-section') openChat();
  else void refresh();
  window.setInterval(() => { if (!document.hidden) void refresh(); }, 5000);
})();
