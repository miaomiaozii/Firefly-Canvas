(() => {
  const status = document.getElementById('status');
  const emptyState = document.getElementById('emptyState');
  const searchEmpty = document.getElementById('searchEmpty');
  const search = document.getElementById('projectSearch');
  const searchBox = document.getElementById('projectSearchBox');
  const searchToggle = document.getElementById('toggleProjectSearch');
  const clearSearch = document.getElementById('clearProjectSearch');
  const showCreateButton = document.getElementById('showCreate');
  const summary = document.getElementById('projectSummary');
  const library = document.getElementById('projectLibrary');
  const grid = document.getElementById('projectGrid');
  const gridCreate = document.getElementById('gridCreate');
  const header = document.querySelector('.project-header');
  const dialog = document.getElementById('createDialog');
  const form = document.getElementById('createForm');
  const nameInput = document.getElementById('projectName');
  const createError = document.getElementById('createError');
  const importFile = document.getElementById('importFile');
  const importButton = document.getElementById('importProject');
  const transferHint = document.getElementById('importHint');
  const transferProgress = document.getElementById('transferProgress');
  const trashPanel = document.getElementById('trashPanel');
  const trashGrid = document.getElementById('trashGrid');
  const trashCount = document.getElementById('trashCount');
  const trashSummary = document.getElementById('trashSummary');
  const trashLabel = document.getElementById('projectTrashLabel');
  const trashEmpty = document.getElementById('trashEmpty');
  const showTrash = document.getElementById('showTrash');
  const closeTrash = document.getElementById('closeTrash');
  const clearTrash = document.getElementById('clearTrash');
  const cleanupDialog = document.getElementById('cleanupPreviewDialog');
  const cleanupProject = document.getElementById('cleanupPreviewProject');
  const cleanupCount = document.getElementById('cleanupCandidateCount');
  const cleanupTotalBytes = document.getElementById('cleanupTotalBytes');
  const cleanupList = document.getElementById('cleanupCandidateList');
  const cleanupError = document.getElementById('cleanupPreviewError');
  const cleanupConfirmArea = document.getElementById('cleanupConfirmArea');
  const cleanupConfirmNote = document.getElementById('cleanupConfirmNote');
  const cleanupConfirmError = document.getElementById('cleanupConfirmError');
  const cleanupConfirmButton = document.getElementById('confirmCleanup');
  const versionsDialog = document.getElementById('versionsDialog');
  const versionsProject = document.getElementById('versionsProject');
  const versionsList = document.getElementById('versionsList');
  const versionsError = document.getElementById('versionsError');
  const versionsDiff = document.getElementById('versionsDiff');
  const versionsDiffSummary = document.getElementById('versionsDiffSummary');
  const versionsDiffList = document.getElementById('versionsDiffList');
  const versionsDiffMore = document.getElementById('versionsDiffMore');
  const versionsConfirmArea = document.getElementById('versionsConfirmArea');
  const versionsRestoreMedia = document.getElementById('versionsRestoreMedia');
  const versionsRestoreButton = document.getElementById('versionsRestore');
  const versionsRestoreError = document.getElementById('versionsRestoreError');
  let versionsSession = null;
  let cleanupSession = null;
  let projects = null;
  let projectRequest = 0;
  let trashRequest = 0;
  let trashedProjects = null;
  let trashBusy = false;
  let transferBusy = false;
  let openMenu = null;
  const tr = key => window.StudioI18n?.t?.(key) || key;
  const trf = (key, fields) => tr(key).replace(/\{(\w+)\}/g, (token, name) => fields[name] ?? token);
  function reportFailure(error, fallback){
    const message = dataError(error, fallback);
    window.ffToast?.error(message);
    return message;
  }
  function responseError(code, data){
    const detail = data?.detail;
    const reason = typeof detail === 'string' ? detail : detail?.message;
    return new Error(reason || trf('projectList.httpError', {code}));
  }
  function syncDockLabels(){
    document.getElementById('projectDock').setAttribute('aria-label', tr('projectList.tools'));
    const count = trashedProjects?.length;
    trashLabel.textContent = count == null ? tr('projectList.trashShort') : trf('projectList.trashWithCount', {count});
    trashSummary.textContent = count == null ? '' : trf('projectList.trashSummary', {count});
  }
  syncDockLabels();
  window.addEventListener('studio-lang-change', () => {
    syncDockLabels();
    render();
  });

  function openProject(project){
    const id = encodeURIComponent(project.id);
    const canvasId = encodeURIComponent(project.canvas_id);
    location.href = `/static/smart-canvas.html?id=${canvasId}&project=${id}&project_mode=1`;
  }
  function showCreate(){ dialog.showModal(); nameInput.focus(); }
  function isCurrentCleanup(session){
    return cleanupDialog.open && cleanupSession === session && cleanupDialog.dataset.projectId === session.projectId;
  }
  async function showCleanupPreview(project){
    // Reopening the same project still starts a different preview and confirmation.
    const session = {projectId: project.id, confirmation: null};
    cleanupSession = session;
    cleanupDialog.dataset.projectId = session.projectId;
    cleanupProject.textContent = project.name;
    cleanupCount.textContent = '…';
    cleanupTotalBytes.textContent = '';
    cleanupError.textContent = '';
    cleanupConfirmError.textContent = '';
    cleanupList.replaceChildren();
    cleanupConfirmButton.hidden = true;
    cleanupConfirmButton.disabled = false;
    cleanupConfirmButton.textContent = tr('projectList.cleanupConfirm');
    cleanupConfirmArea.hidden = true;
    cleanupDialog.showModal();
    try {
      const response = await fetch(
        `/api/project-library/${encodeURIComponent(session.projectId)}/cleanup-preview`,
        {method:'GET'},
      );
      const data = await response.json().catch(() => ({}));
      if(!isCurrentCleanup(session)) return;
      if(!response.ok) throw responseError(response.status, data);
      const preview = data.preview || {};
      const candidates = Array.isArray(preview.candidates) ? preview.candidates : [];
      cleanupCount.textContent = String(preview.candidate_count || 0);
      cleanupTotalBytes.textContent = ` · ${Number(preview.total_bytes || 0).toLocaleString()} B`;
      if(!candidates.length){
        const empty = document.createElement('p');
        empty.className = 'cleanup-empty';
        empty.textContent = tr('projectList.cleanupEmpty');
        cleanupList.appendChild(empty);
      } else {
        session.confirmation = {
          revision: Number(preview.revision || 0),
          ownership_proof: String(preview.ownership_proof || ''),
          candidate_asset_ids: candidates.map(item => String(item.asset_id || '')),
        };
        cleanupConfirmArea.hidden = false;
        cleanupConfirmButton.hidden = false;
        cleanupConfirmButton.disabled = false;
      }
      candidates.forEach(candidate => {
        const item = document.createElement('article');
        item.className = 'cleanup-candidate';
        const thumbnail = document.createElement(candidate.kind === 'video' ? 'video' : 'img');
        thumbnail.src = candidate.thumbnail_url;
        thumbnail.setAttribute('aria-label', candidate.name || candidate.asset_id || '');
        if(candidate.kind === 'video'){
          thumbnail.preload = 'metadata';
          thumbnail.muted = true;
        } else {
          thumbnail.alt = '';
          thumbnail.loading = 'lazy';
        }
        const details = document.createElement('div');
        const name = document.createElement('strong');
        name.textContent = candidate.name || candidate.asset_id;
        const source = document.createElement('span');
        source.textContent = tr(`projectList.cleanupSource.${candidate.source_category}`);
        const size = document.createElement('span');
        size.textContent = `${Number(candidate.size || 0).toLocaleString()} B`;
        details.append(name, source, size);
        item.append(thumbnail, details);
        cleanupList.appendChild(item);
      });
    } catch(error) {
      if(!isCurrentCleanup(session)) return;
      cleanupCount.textContent = '0';
      cleanupError.textContent = reportFailure(error, 'projectList.cleanupFailed');
      session.confirmation = null;
      cleanupConfirmButton.hidden = true;
      cleanupConfirmArea.hidden = true;
    }
  }
  cleanupConfirmButton.addEventListener('click', async () => {
    if(!cleanupDialog.open || cleanupConfirmButton.hidden || cleanupConfirmButton.disabled) return;
    const session = cleanupSession;
    if(!session?.confirmation || !isCurrentCleanup(session)){
      cleanupConfirmError.textContent = reportFailure(null, 'projectList.cleanupRepreview');
      return;
    }
    cleanupConfirmButton.disabled = true;
    cleanupConfirmButton.textContent = tr('projectList.cleanupConfirming');
    cleanupConfirmError.textContent = '';
    try {
      const response = await fetch(
        `/api/project-library/${encodeURIComponent(session.projectId)}/cleanup-execute`,
        {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body: JSON.stringify(session.confirmation),
        },
      );
      const data = await response.json().catch(() => ({}));
      if(!isCurrentCleanup(session)) return;
      if(!response.ok){
        const detail = String(data.detail || '');
        const expired = detail.includes('重新预览');
        cleanupConfirmError.textContent = expired
          ? tr('projectList.cleanupRepreview')
          : (detail || tr('projectList.cleanupConfirmFailed'));
        window.ffToast?.error(cleanupConfirmError.textContent);
        // 确认已失效：保持禁用，用户必须重新预览。
        cleanupConfirmButton.disabled = expired;
        return;
      }
      const result = data.result || {};
      if(result.complete){
        session.confirmation = null;
        cleanupConfirmButton.hidden = true;
        cleanupConfirmArea.hidden = true;
        cleanupCount.textContent = '0';
        cleanupTotalBytes.textContent = '';
        cleanupList.replaceChildren();
        const done = document.createElement('p');
        done.className = 'cleanup-empty';
        done.textContent = tr('projectList.cleanupDone')
          .replace('{count}', String(result.deleted_count || 0))
          .replace('{bytes}', Number(result.deleted_bytes || 0).toLocaleString());
        cleanupList.appendChild(done);
        await load();
        return;
      }
      cleanupConfirmError.textContent = tr('projectList.cleanupPartial')
        .replace('{count}', String(result.deleted_count || 0));
      window.ffToast?.error(cleanupConfirmError.textContent);
      cleanupConfirmButton.disabled = false;
    } catch(error) {
      if(!isCurrentCleanup(session)) return;
      cleanupConfirmError.textContent = reportFailure(error, 'projectList.cleanupConfirmFailed');
      cleanupConfirmButton.disabled = false;
    } finally {
      if(isCurrentCleanup(session) && !cleanupConfirmButton.hidden) cleanupConfirmButton.textContent = tr('projectList.cleanupConfirm');
    }
  });
  function addProjectCover(thumb, project, inTrash){
    const url = project.cover_thumbnail_url;
    const prefix = `/api/project-library/${inTrash ? 'trash/' : ''}${encodeURIComponent(project.id)}/cover/`;
    // 只加载卡片所属项目在当前列表中的封面路由。
    if(typeof url !== 'string' || !url.startsWith(prefix)) return;
    const assetId = url.slice(prefix.length);
    if(!/^[a-zA-Z0-9._-]+$/.test(assetId) || assetId === '.' || assetId === '..') return;

    const cover = document.createElement('img');
    cover.className = 'project-cover';
    cover.alt = '';
    cover.loading = 'lazy';
    cover.decoding = 'async';
    cover.addEventListener('load', () => cover.classList.add('is-loaded'), {once:true});
    cover.addEventListener('error', () => cover.remove(), {once:true});
    cover.src = url;
    thumb.appendChild(cover);
  }
  function cardBase(project, inTrash = false){
    const card = document.createElement('article');
    card.className = 'project-card';
    card.dataset.projectId = project.id;
    card.innerHTML = `
      <div class="project-thumb" aria-hidden="true">
        <svg class="project-thumb-mark" viewBox="0 0 96 64">
          <path class="project-thumb-frame" d="M29 12H16v11m51-11h13v11M16 41v11h13m51-11h13V41"/>
          <path d="M29 39c9 0 10-11 19-11s10 8 19 8"/>
          <circle cx="29" cy="39" r="4"/>
          <circle cx="48" cy="28" r="6"/>
          <circle cx="67" cy="36" r="4"/>
        </svg>
      </div>
      <div class="project-meta"><h2></h2><time hidden></time></div>`;
    addProjectCover(card.querySelector('.project-thumb'), project, inTrash);
    const title = card.querySelector('h2');
    title.textContent = project.name;
    title.title = project.name;
    const updated = new Date(project.updated_at);
    if(project.updated_at && !Number.isNaN(updated.getTime())){
      const time = card.querySelector('time');
      time.dateTime = updated.toISOString();
      time.title = formatVersionsTime(updated);
      const parts = [formatProjectAge(updated)];
      if(Number.isSafeInteger(project.node_count) && project.node_count >= 0){
        parts.unshift(trf('projectList.versionsNodes', {count: project.node_count}));
      }
      time.textContent = parts.join(' · ');
      time.hidden = false;
    }
    return card;
  }
  function closeProjectMenu(restoreFocus = false){
    if(!openMenu) return;
    const {trigger, menu} = openMenu;
    openMenu = null;
    trigger.setAttribute('aria-expanded', 'false');
    menu.hidden = true;
    if(restoreFocus) trigger.focus({preventScroll:true});
  }
  function menuItems(menu){
    return [...menu.querySelectorAll('.project-action:not(:disabled)')];
  }
  function showProjectMenu(trigger, menu, last = false){
    closeProjectMenu();
    openMenu = {trigger, menu};
    trigger.setAttribute('aria-expanded', 'true');
    menu.hidden = false;
    menu.classList.remove('opens-above');
    const rect = menu.getBoundingClientRect();
    const below = window.innerHeight - rect.top;
    const top = Math.max(0, header.getBoundingClientRect().bottom);
    const above = trigger.closest('.project-card').getBoundingClientRect().top - top;
    const flip = menu.scrollHeight > below && above > below;
    menu.classList.toggle('opens-above', flip);
    menu.style.setProperty('--menu-available', `${Math.max(trigger.offsetHeight, flip ? above : below)}px`);
    const items = menuItems(menu);
    (last ? items.at(-1) : items[0])?.focus();
  }
  function wireProjectMenu(trigger, menu){
    trigger.addEventListener('click', () => {
      if(openMenu?.trigger === trigger) closeProjectMenu(true);
      else showProjectMenu(trigger, menu);
    });
    trigger.addEventListener('keydown', event => {
      if(event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
      event.preventDefault();
      showProjectMenu(trigger, menu, event.key === 'ArrowUp');
    });
    // 保留原生 Tab 顺序与下载链接语义；方向键提供菜单内的快捷导航。
    menu.addEventListener('keydown', event => {
      const items = menuItems(menu);
      if(!items.length) return;
      const index = items.indexOf(document.activeElement);
      let next;
      if(event.key === 'ArrowDown') next = items[(index + 1) % items.length];
      else if(event.key === 'ArrowUp') next = items[(index + items.length - 1) % items.length];
      else if(event.key === 'Home') next = items[0];
      else if(event.key === 'End') next = items.at(-1);
      else if(event.key === ' ' && event.target.matches('a[download]')){
        event.preventDefault();
        event.target.click();
        return;
      } else return;
      event.preventDefault();
      next.focus();
    });
    menu.addEventListener('click', event => {
      if(event.target.closest('.project-action')) closeProjectMenu(true);
    }, true);
  }
  function dismissOutsideMenu(event){
    if(openMenu && !openMenu.trigger.contains(event.target) && !openMenu.menu.contains(event.target)){
      closeProjectMenu();
    }
  }
  document.addEventListener('click', dismissOutsideMenu);
  document.addEventListener('focusin', dismissOutsideMenu);
  document.addEventListener('keydown', event => {
    if(openMenu && event.key === 'Escape'){
      event.preventDefault();
      closeProjectMenu(true);
    }
  });
  window.addEventListener('resize', () => closeProjectMenu(true));

  function projectCard(project){
    const card = cardBase(project);
    const id = encodeURIComponent(project.id);
    const title = card.querySelector('h2');
    title.id = `project-name-${id}`;
    const time = card.querySelector('time');
    time.id = `project-time-${id}`;
    card.insertAdjacentHTML('beforeend', `
      <button class="project-open" type="button"></button>
      <button class="tool-button tool-icon project-more" type="button" aria-expanded="false">⋯</button>
      <div class="project-menu" role="group" hidden>
        <button class="project-action project-versions" type="button"></button>
        <button class="project-action project-rename" type="button"></button>
        <button class="project-action project-duplicate" type="button"></button>
        <a class="project-action project-export" download></a>
        <button class="project-action project-cleanup-preview" type="button"></button>
        <hr>
        <button class="project-action danger project-trash" type="button"></button>
      </div>`);
    const open = card.querySelector('.project-open');
    open.setAttribute('aria-labelledby', title.id);
    if(!time.hidden) open.setAttribute('aria-describedby', time.id);
    // The open control covers the card and receives hover instead of the time element.
    open.title = time.hidden ? project.name : `${project.name}\n${time.title}`;
    open.addEventListener('click', () => openProject(project));
    const menu = card.querySelector('.project-menu');
    const more = card.querySelector('.project-more');
    more.id = `project-more-${id}`;
    more.setAttribute('aria-label', tr('projectList.more').replace('{name}', () => project.name));
    menu.id = `project-menu-${id}`;
    menu.setAttribute('aria-labelledby', more.id);
    more.setAttribute('aria-controls', menu.id);
    wireProjectMenu(more, menu);
    const versionsButton = card.querySelector('.project-versions');
    versionsButton.textContent = tr('projectList.versions');
    versionsButton.addEventListener('click', () => showVersions(project));
    const renameButton = card.querySelector('.project-rename');
    renameButton.textContent = tr('projectList.rename');
    renameButton.addEventListener('click', () => renameFromCard(project, renameButton));
    const cleanupButton = card.querySelector('.project-cleanup-preview');
    if(project.cleanup_preview_available){
      cleanupButton.textContent = tr('projectList.cleanupPreview');
      cleanupButton.addEventListener('click', () => showCleanupPreview(project));
    } else {
      cleanupButton.remove();
    }
    const exportLink = card.querySelector('.project-export');
    exportLink.href = `/api/project-library/${encodeURIComponent(project.id)}/export`;
    exportLink.textContent = tr('projectList.export');
    exportLink.addEventListener('click', event => {
      event.preventDefault();
      exportFromCard(project, exportLink.href);
    });
    const duplicateButton = card.querySelector('.project-duplicate');
    duplicateButton.textContent = tr('projectList.duplicate');
    duplicateButton.addEventListener('click', async () => {
      duplicateButton.disabled = true;
      try {
        await requestProjectMutation(`/api/project-library/${encodeURIComponent(project.id)}/duplicate`, 'POST', 'projectList.duplicateFailed');
        await load();
      } catch(error) {
        status.textContent = reportFailure(error, 'projectList.duplicateFailed');
      } finally {
        duplicateButton.disabled = false;
      }
    });
    const deleteButton = card.querySelector('.project-trash');
    deleteButton.textContent = tr('projectList.delete');
    deleteButton.addEventListener('click', async () => {
      deleteButton.disabled = true;
      try {
        // #347：软删除可撤销；只有永久删除需要二次确认。
        const result = await requestProjectMutation(`/api/project-library/${id}`, 'DELETE', 'projectList.deleteFailed');
        await refreshLibrary();
        const toastKey = result.metadata_missing ? 'projectList.deletedMetadataMissingToast' : 'projectList.deletedToast';
        window.ffToast?.info(tr(toastKey).replace('{name}', () => project.name), {
          timeoutMs: 8000,
          action: {
            label: tr('common.undo'),
            run: async () => {
              try {
                await restoreProject(project);
                window.ffToast?.success(tr('projectList.restoredToast').replace('{name}', () => project.name));
              } catch(error) {
                reportFailure(error, 'projectList.restoreFailed');
              }
            }
          }
        });
      } catch(error) {
        status.textContent = reportFailure(error, 'projectList.deleteFailed');
      } finally {
        deleteButton.disabled = false;
      }
    });
    return card;
  }
  function focusCard(container, id, selector, fallback){
    const card = container.querySelector(`[data-project-id="${CSS.escape(id)}"]`);
    (card?.querySelector(selector) || fallback).focus({preventScroll:true});
  }
  function render(){
    if(!projects) return;
    const query = search.value.trim();
    const normalized = query.toLocaleLowerCase();
    const visible = projects.filter(project => project.name.toLocaleLowerCase().includes(normalized));
    const active = document.activeElement;
    const focusedCard = active.closest('#projectGrid .project-card');
    closeProjectMenu();
    grid.querySelectorAll('.project-card').forEach(card => card.remove());
    grid.append(...visible.map(projectCard));
    summary.textContent = query
      ? tr('projectList.searchSummary').replace(/\{(query|count)\}/g, (_, key) => key === 'query' ? query : String(visible.length))
      : tr('projectList.summary').replace('{count}', String(visible.length));
    gridCreate.hidden = Boolean(query);
    emptyState.hidden = Boolean(query) || projects.length !== 0;
    searchEmpty.hidden = !query || visible.length !== 0;
    if(focusedCard) focusCard(grid, focusedCard.dataset.projectId, active.matches('.project-open') ? '.project-open' : '.project-more', gridCreate.hidden ? search : gridCreate);
  }
  async function requestProjectMutation(url, method, failureKey){
    const response = await fetch(url, {method}).catch(() => { throw new Error(tr(failureKey)); });
    const data = await response.json().catch(() => ({}));
    if(!response.ok) throw responseError(response.status, data);
    return data;
  }
  async function renameFromCard(project, button){
    if(button.disabled) return;
    button.disabled = true;
    try {
      const input = await window.ffDialog?.input({
        title: tr('projectList.rename'), label: tr('projectList.projectName'), value: project.name,
        okText: tr('projectList.rename'), cancelText: tr('common.cancel'),
      });
      if(typeof input !== 'string') return;
      const title = input.trim();
      if(!title) return;
      if(title.length > 60) throw new Error(tr('projectList.renameTooLong'));
      if(title === project.name) return;
      const url = `/api/project-library/${encodeURIComponent(project.id)}`;
      const opened = await requestProjectMutation(url, 'GET', 'projectList.renameFailed');
      const revision = opened.canvas?.revision;
      if(!Number.isSafeInteger(revision)) throw new Error(tr('projectList.renameFailed'));
      // The canvas title is the source of the project name. Do not overwrite a title changed while the dialog was open.
      if(opened.canvas.title !== project.name) throw new Error(tr('projectList.renameConflict'));
      const response = await fetch(`${url}/canvas`, {
        method:'PATCH', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({base_revision:revision, mutations:[{op:'set_canvas_meta', title}]}),
      });
      const result = await response.json().catch(() => ({}));
      if(response.status === 409) throw new Error(tr('projectList.renameConflict'));
      if(!response.ok) throw responseError(response.status, result);
      if(result.saved === false){
        const flushed = await requestProjectMutation(`${url}/flush`, 'POST', 'projectList.renameFailed');
        if(flushed.saved === false || Number(flushed.revision) < Number(result.revision)){
          throw new Error(tr('projectList.renameNotSaved'));
        }
      }
      await load();
    } catch(error) {
      status.textContent = reportFailure(error, 'projectList.renameFailed');
    } finally {
      button.disabled = false;
    }
  }
  async function restoreProject(project){
    const {project: restored} = await requestProjectMutation(`/api/project-library/trash/${encodeURIComponent(project.id)}/restore`, 'POST', 'projectList.restoreFailed');
    // #554：缺 project.json 的项目不会出现在首页，交给画布恢复向导。
    if(restored?.metadata_missing){
      openProject(restored);
      return;
    }
    await refreshLibrary();
  }
  function trashCard(project){
    const card = cardBase(project, true);
    card.classList.add('trash-card');
    const badge = document.createElement('small');
    badge.className = 'trash-badge project-note';
    badge.dataset.i18n = project.metadata_missing ? 'projectList.metadataMissingBadge' : 'projectList.trashedBadge';
    badge.textContent = tr(badge.dataset.i18n);
    card.querySelector('.project-meta').append(badge);
    card.insertAdjacentHTML('beforeend', `<div class="trash-actions"><button class="project-action restore" type="button"></button><button class="project-action danger purge" type="button"></button></div>`);
    const restore = card.querySelector('.restore');
    const purge = card.querySelector('.purge');
    restore.textContent = tr('projectList.restore');
    purge.textContent = tr('projectList.purge');
    const act = (callback, failureKey) => async () => {
      if(trashBusy) return;
      setTrashBusy(true);
      status.textContent = '';
      try {
        await callback();
      } catch(error) {
        status.textContent = reportFailure(error, failureKey);
      } finally {
        setTrashBusy(false);
      }
    };
    restore.addEventListener('click', act(() => restoreProject(project), 'projectList.restoreFailed'));
    purge.addEventListener('click', act(async () => {
      // #347：永久删除无法撤销，必须先确认。
      const confirmKey = project.metadata_missing ? 'projectList.purgeMetadataMissingConfirm' : 'projectList.purgeConfirm';
      if(!(await window.ffDialog?.ask({
        title: tr('common.confirmTitle'),
        message: tr(confirmKey).replace('{name}', () => project.name),
        confirmText: tr('projectList.purge'),
        cancelText: tr('common.cancel'),
        danger: true,
      }))) return;
      await permanentlyDeleteProject(project);
      await loadTrash();
    }, 'projectList.purgeFailed'));
    return card;
  }
  function permanentlyDeleteProject(project){
    return requestProjectMutation(`/api/project-library/trash/${encodeURIComponent(project.id)}`, 'DELETE', 'projectList.purgeFailed');
  }
  function setTrashBusy(busy){
    trashBusy = busy;
    if(clearTrash) clearTrash.disabled = busy || !trashedProjects?.length;
    trashGrid.querySelectorAll('.trash-actions button').forEach(button => { button.disabled = busy; });
  }
  clearTrash?.addEventListener('click', async () => {
    if(trashBusy || trashPanel.hidden || !trashedProjects?.length) return;
    // Both approvals apply to this list only; projects added later must not be deleted by it.
    const targets = trashedProjects.slice();
    status.textContent = '';
    setTrashBusy(true);
    let next = 0;
    let deleting = false;
    try {
      const fields = {count: targets.length};
      for(const key of ['projectList.clearTrashConfirm', 'projectList.clearTrashConfirmAgain']){
        const approved = await window.ffDialog?.ask({
          title: tr('projectList.clearTrash'), message: trf(key, fields), danger: true,
          confirmText: tr('projectList.purge'), cancelText: tr('common.cancel'),
        });
        if(approved !== true || trashPanel.hidden) return;
      }
      deleting = true;
      for(; next < targets.length; next++) await permanentlyDeleteProject(targets[next]);
      await loadTrash();
      window.ffToast?.success(trf('projectList.clearTrashDone', fields));
    } catch(error) {
      // Re-read after a failed response: the server may have removed the project before the connection broke.
      if(deleting) await loadTrash();
      const stillInTrash = trashedProjects && new Set(trashedProjects.map(project => project.id));
      const remaining = targets.slice(next).filter(project => !stillInTrash || stillInTrash.has(project.id));
      const names = remaining.map(project => project.name || project.id).join(tr('projectList.listSeparator'));
      status.textContent = trf(stillInTrash ? 'projectList.clearTrashStopped' : 'projectList.clearTrashUnverified', {
        reason: dataError(error, 'projectList.purgeFailed'), count: remaining.length, names,
      });
      window.ffToast?.error(status.textContent);
    } finally {
      setTrashBusy(false);
      if(!trashPanel.hidden && document.activeElement === document.body){
        (clearTrash.disabled ? closeTrash : clearTrash).focus({preventScroll:true});
      }
    }
  });
  async function loadTrash(){
    const request = ++trashRequest;
    trashedProjects = null;
    setTrashBusy(trashBusy);
    try {
      const response = await fetch('/api/project-library/trash');
      const data = await response.json().catch(() => ({}));
      if(request !== trashRequest) return;
      if(!response.ok) throw responseError(response.status, data);
      const trashed = data.projects || [];
      trashedProjects = trashed;
      const active = document.activeElement;
      const focusedCard = active.closest('#trashGrid .trash-card');
      trashCount.textContent = String(trashed.length);
      trashCount.hidden = trashed.length === 0;
      syncDockLabels();
      trashGrid.replaceChildren(...trashed.map(trashCard));
      trashEmpty.hidden = trashed.length !== 0;
      setTrashBusy(trashBusy);
      if(focusedCard) focusCard(trashGrid, focusedCard.dataset.projectId, active.matches('.purge') ? '.purge' : '.restore', closeTrash);
    } catch(error) {
      if(request !== trashRequest) return;
      trashCount.hidden = true;
      syncDockLabels();
      if(!trashPanel.hidden) status.textContent = reportFailure(error, 'projectList.trashFailed');
    }
  }
  function dataError(error, fallback){
    return error instanceof TypeError ? tr(fallback) : error?.message || tr(fallback);
  }
  async function load(){
    const request = ++projectRequest;
    try {
      const response = await fetch('/api/project-library');
      const data = await response.json().catch(() => ({}));
      if(!response.ok) throw responseError(response.status, data);
      if(request !== projectRequest) return;
      projects = data.projects || [];
      status.textContent = '';
      render();
    } catch(error) {
      if(request === projectRequest) status.textContent = reportFailure(error, 'projectList.readFailed');
    }
  }
  function refreshLibrary(){
    return Promise.all([load(), loadTrash()]);
  }
  showCreateButton.addEventListener('click', showCreate);
  gridCreate.addEventListener('click', showCreate);
  document.getElementById('cancelCreate').addEventListener('click', () => dialog.close());
  document.getElementById('closeCleanupPreview').addEventListener('click', () => cleanupDialog.close());
  cleanupDialog.addEventListener('close', () => {
    // Native close events are queued; a newer dialog may already be open.
    if(cleanupDialog.open) return;
    const session = cleanupSession;
    cleanupSession = null;
    delete cleanupDialog.dataset.projectId;
    if(session && !library.hidden && document.activeElement === document.body){
      focusCard(grid, session.projectId, '.project-more', gridCreate.hidden ? search : gridCreate);
    }
  });
  importButton.addEventListener('click', () => importFile.click());
  function closeTrashPanel(){
    trashPanel.hidden = true;
    library.hidden = false;
    showTrash.setAttribute('aria-expanded', 'false');
  }
  function closeSearchBox({restoreFocus = true} = {}){
    if(searchBox.hidden) return;
    search.value = '';
    searchBox.hidden = true;
    searchToggle.hidden = false;
    render();
    if(restoreFocus) searchToggle.focus({preventScroll:true});
  }
  searchToggle.addEventListener('click', () => {
    if(!trashPanel.hidden) closeTrashPanel();
    searchToggle.hidden = true;
    searchBox.hidden = false;
    search.focus();
  });
  clearSearch.addEventListener('click', () => closeSearchBox());
  searchBox.addEventListener('keydown', event => {
    if(event.key !== 'Escape' || event.isComposing) return;
    event.preventDefault();
    closeSearchBox();
  });
  showTrash.addEventListener('click', () => {
    if(!trashPanel.hidden){ closeTrashPanel(); return; }
    closeSearchBox({restoreFocus:false});
    closeProjectMenu();
    trashPanel.hidden = false;
    library.hidden = true;
    showTrash.setAttribute('aria-expanded', 'true');
    window.scrollTo(0, 0);
    closeTrash.focus({preventScroll:true});
    loadTrash();
  });
  closeTrash.addEventListener('click', () => {
    closeTrashPanel();
    showTrash.focus();
  });
  search.addEventListener('input', render);
  function showTransferProgress(key, event){
    const measurable = event?.lengthComputable && event.total > 0;
    transferHint.textContent = measurable
      ? trf('projectList.transferPercent', {stage: tr(key), percent: Math.min(100, Math.floor(100 * event.loaded / event.total))})
      : tr(key);
    if(measurable){
      transferProgress.max = event.total;
      transferProgress.value = event.loaded;
    } else {
      transferProgress.removeAttribute('value');
    }
  }
  async function withProjectTransfer(startKey, failureKey, run){
    if(transferBusy) return;
    transferBusy = true;
    importButton.disabled = true;
    transferHint.hidden = transferProgress.hidden = false;
    showTransferProgress(startKey);
    try {
      await run();
    } catch(error) {
      const action = tr(failureKey);
      const reason = dataError(error, failureKey);
      status.textContent = reason === action ? action : trf('projectList.operationFailed', {action, reason});
      window.ffToast?.error(status.textContent);
    } finally {
      transferHint.hidden = transferProgress.hidden = true;
      transferBusy = false;
      importButton.disabled = false;
    }
  }
  function transferProject(method, url, body, responseType, observe){
    // XHR provides browser-observed upload bytes and can receive the download as a Blob.
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open(method, url);
      request.responseType = responseType;
      observe(request);
      request.addEventListener('load', () => resolve(request), {once:true});
      request.addEventListener('error', () => reject(new Error(tr('projectList.transferNetworkError'))), {once:true});
      request.addEventListener('abort', () => reject(new Error(tr('projectList.transferAborted'))), {once:true});
      request.send(body);
    });
  }
  function saveExportBlob(blob, request, name){
    const disposition = request.getResponseHeader('Content-Disposition') || '';
    let filename = disposition.match(/(?:^|;)\s*filename="([^"]+)"/i)?.[1] || `${name}.fly`;
    const encoded = disposition.match(/(?:^|;)\s*filename\*=UTF-8''([^;]+)/i)?.[1];
    if(encoded){
      try { filename = decodeURIComponent(encoded); } catch { /* Keep the plain fallback for a malformed header. */ }
    }
    const href = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = href;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    // Let the browser acquire the object URL before releasing it.
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }
  function exportFromCard(project, url){
    return withProjectTransfer('projectList.exportPreparing', 'projectList.exportFailed', async () => {
      const result = await transferProject('GET', url, null, 'blob', request => {
        request.addEventListener('progress', event => showTransferProgress('projectList.exporting', event));
      });
      if(result.status < 200 || result.status >= 300){
        let data;
        if(result.response?.size < 65536) data = await result.response.text().then(JSON.parse).catch(() => null);
        throw responseError(result.status, data);
      }
      if(!result.response?.size) throw new Error(tr('projectList.exportEmpty'));
      saveExportBlob(result.response, result, project.name);
    });
  }
  importFile.addEventListener('change', async () => {
    const file = importFile.files?.[0];
    importFile.value = '';
    if(!file) return;
    await withProjectTransfer('projectList.importing', 'projectList.importFailed', async () => {
      const body = new FormData();
      body.append('file', file, file.name);
      const result = await transferProject('POST', '/api/project-library/import', body, 'json', request => {
        request.upload.addEventListener('progress', event => showTransferProgress('projectList.importing', event));
        request.upload.addEventListener('load', () => showTransferProgress('projectList.importProcessing'), {once:true});
      });
      if(result.status < 200 || result.status >= 300) throw responseError(result.status, result.response);
      if(!result.response?.project?.id || !result.response.project.canvas_id) throw new Error(tr('projectList.importBadResponse'));
      openProject(result.response.project);
    });
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    createError.textContent = '';
    const name = nameInput.value.trim();
    if(!name){ createError.textContent = reportFailure(null, 'projectList.enterName'); return; }
    try {
      const response = await fetch('/api/project-library', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name}),
      });
      const data = await response.json().catch(() => ({}));
      if(!response.ok) throw responseError(response.status, data);
      openProject(data.project);
    } catch(error) {
      createError.textContent = reportFailure(error, 'projectList.createFailed');
    }
  });
  // ── 版本历史 / diff 确认 / 回滚（issue #257；先存当前再回滚，ADR 0018 语义）────────
  function versionsApiUrl(projectId, suffix){
    return `/api/project-library/${encodeURIComponent(projectId)}/versions${suffix || ''}`;
  }
  function versionsLabel(label){
    if(label === 'auto') return tr('projectList.versionsLabelAuto');
    if(label === 'pre-restore') return tr('projectList.versionsLabelPreRestore');
    return String(label || '');
  }
  function projectDateLocale(){
    return window.StudioI18n?.lang?.() === 'en' ? 'en-US' : 'zh-CN';
  }
  function formatProjectAge(date){
    const minutes = Math.floor((Date.now() - date.getTime()) / 60_000);
    if(minutes < 1) return tr('projectList.updatedJustNow');
    if(minutes >= 7 * 24 * 60) return date.toLocaleDateString(projectDateLocale());
    const relative = new Intl.RelativeTimeFormat(projectDateLocale());
    if(minutes >= 24 * 60) return relative.format(-Math.floor(minutes / (24 * 60)), 'day');
    if(minutes >= 60) return relative.format(-Math.floor(minutes / 60), 'hour');
    return relative.format(-minutes, 'minute');
  }
  function formatVersionsTime(value){
    if(!value) return '';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString(projectDateLocale());
  }
  function isCurrentVersions(session){
    return versionsDialog.open && versionsSession === session;
  }
  function resetVersionsDialog(project){
    versionsProject.textContent = project.name;
    versionsError.textContent = '';
    versionsList.replaceChildren();
    versionsDiff.hidden = true;
    versionsDiffSummary.textContent = '';
    versionsDiffList.replaceChildren();
    versionsDiffMore.hidden = true;
    versionsConfirmArea.hidden = true;
    versionsRestoreError.textContent = '';
    versionsRestoreButton.hidden = true;
    versionsRestoreButton.disabled = false;
    versionsRestoreButton.textContent = tr('projectList.versionsRestoreConfirm');
  }
  function showVersions(project){
    const session = {projectId: project.id, diff: null, listRequest: null};
    versionsSession = session;
    resetVersionsDialog(project);
    versionsDialog.showModal();
    loadVersionsList(session);
  }
  async function loadVersionsList(session){
    if(!isCurrentVersions(session)) return;
    const request = {};
    session.listRequest = request;
    const isCurrent = () => isCurrentVersions(session) && session.listRequest === request;
    versionsError.textContent = '';
    try {
      const response = await fetch(versionsApiUrl(session.projectId), {method:'GET'});
      const data = await response.json().catch(() => ({}));
      if(!isCurrent()) return;
      if(!response.ok) throw new Error(String(data.detail || tr('projectList.versionsFailed')));
      renderVersionsList(session, Array.isArray(data.versions) ? data.versions : []);
    } catch(error){
      if(!isCurrent()) return;
      versionsList.replaceChildren();
      versionsError.textContent = reportFailure(error, 'projectList.versionsFailed');
    }
  }
  function renderVersionsList(session, versions){
    versionsList.replaceChildren();
    if(!versions.length){
      const empty = document.createElement('p');
      empty.className = 'versions-empty';
      empty.textContent = tr('projectList.versionsEmpty');
      versionsList.appendChild(empty);
      return;
    }
    versions.forEach(version => {
      const item = document.createElement('article');
      item.className = 'versions-item';
      const info = document.createElement('div');
      info.className = 'versions-item-info';
      const title = document.createElement('strong');
      title.textContent = `#${version.id} · ${versionsLabel(version.label)}`;
      const meta = document.createElement('span');
      meta.className = 'versions-item-meta';
      meta.textContent = tr('projectList.versionsNodes').replace('{count}', String(version.node_count || 0)) + ' · ' + formatVersionsTime(version.created_at);
      info.append(title, meta);
      const actions = document.createElement('div');
      actions.className = 'versions-item-actions';
      const diffButton = document.createElement('button');
      diffButton.type = 'button';
      diffButton.className = 'button secondary';
      diffButton.textContent = tr('projectList.versionsCompare');
      diffButton.addEventListener('click', () => showVersionDiff(session, version.id, false));
      const restoreButton = document.createElement('button');
      restoreButton.type = 'button';
      restoreButton.className = 'button primary';
      restoreButton.textContent = tr('projectList.versionsRestore');
      restoreButton.addEventListener('click', () => showVersionDiff(session, version.id, true));
      actions.append(diffButton, restoreButton);
      item.append(info, actions);
      versionsList.appendChild(item);
    });
  }
  function isCurrentVersionDiff(session, diff){
    return isCurrentVersions(session) && session.diff === diff;
  }
  async function showVersionDiff(session, versionId, withConfirm){
    if(!isCurrentVersions(session)) return;
    // Compare and restore preview share the display, but only the latest intent can authorize a restore.
    const diff = {versionId, canRestore: false};
    session.diff = diff;
    versionsError.textContent = '';
    versionsDiff.hidden = false;
    versionsDiffSummary.textContent = '…';
    versionsDiffList.replaceChildren();
    versionsDiffMore.hidden = true;
    versionsConfirmArea.hidden = true;
    versionsRestoreError.textContent = '';
    versionsRestoreButton.hidden = true;
    versionsRestoreButton.disabled = false;
    versionsRestoreButton.textContent = tr('projectList.versionsRestoreConfirm');
    try {
      const query = withConfirm ? 'base=current&preview_restore=1' : 'base=current';
      const response = await fetch(versionsApiUrl(session.projectId, `/${encodeURIComponent(versionId)}/diff?${query}`), {method:'GET'});
      const data = await response.json().catch(() => ({}));
      if(!isCurrentVersionDiff(session, diff)) return;
      if(!response.ok) throw new Error(String(data.detail || tr('projectList.versionsDiffFailed')));
      renderVersionDiff(data);
      if(withConfirm){
        const media = data.restore_preview;
        if(media?.project_id !== session.projectId || media.version_id !== versionId
            || !Number.isSafeInteger(media.revision) || media.revision < 0
            || typeof media.plan_token !== 'string' || !media.plan_token
            || !Array.isArray(media.restorable_asset_ids) || !Array.isArray(media.missing_asset_ids)){
          throw new Error(tr('projectList.versionsPreviewUnavailable'));
        }
        versionsRestoreMedia.replaceChildren();
        if(media.restorable_asset_ids.length){
          const note = document.createElement('p');
          note.textContent = tr('projectList.versionsMediaRestorable').replace('{count}', String(media.restorable_asset_ids.length));
          versionsRestoreMedia.appendChild(note);
        }
        if(media.missing_asset_ids.length){
          const note = document.createElement('p');
          note.textContent = tr('projectList.versionsMediaMissing').replace('{count}', String(media.missing_asset_ids.length));
          const list = document.createElement('ul');
          for(const id of media.missing_asset_ids){
            const item = document.createElement('li');
            item.textContent = String(id);
            list.appendChild(item);
          }
          versionsRestoreMedia.append(note, list);
        }
        diff.restoreIntent = {base_revision: media.revision, plan_token: media.plan_token};
        diff.canRestore = true;
        versionsConfirmArea.hidden = false;
        versionsRestoreButton.hidden = false;
      }
    } catch(error){
      if(!isCurrentVersionDiff(session, diff)) return;
      versionsDiffSummary.textContent = reportFailure(error, 'projectList.versionsDiffFailed');
    }
  }
  function renderVersionDiff(data){
    const added = Array.isArray(data.added) ? data.added : [];
    const removed = Array.isArray(data.removed) ? data.removed : [];
    const changed = Array.isArray(data.changed) ? data.changed : [];
    versionsDiffSummary.textContent = tr('projectList.versionsDiffSummary')
      .replace('{from}', String((data.stats && data.stats.nodes_from) || 0))
      .replace('{to}', String((data.stats && data.stats.nodes_to) || 0))
      .replace('{added}', String(added.length))
      .replace('{removed}', String(removed.length))
      .replace('{changed}', String(changed.length));
    const list = versionsDiffList;
    list.replaceChildren();
    const MAX = 20;
    let shown = 0;
    let hiddenCount = 0;
    const appendEntry = (kind, entry) => {
      if(shown >= MAX){ hiddenCount += 1; return; }
      const line = document.createElement('p');
      line.className = `versions-diff-item versions-diff-${kind}`;
      const mark = kind === 'added' ? '+' : (kind === 'removed' ? '−' : '~');
      line.textContent = `${mark} ${entry.label || entry.id} (${entry.id})`;
      list.appendChild(line);
      shown += 1;
    };
    removed.forEach(entry => appendEntry('removed', entry));
    added.forEach(entry => appendEntry('added', entry));
    changed.forEach(entry => appendEntry('changed', entry));
    if(added.length + removed.length + changed.length === 0){
      const same = document.createElement('p');
      same.className = 'versions-diff-item';
      same.textContent = tr('projectList.versionsNoDiff');
      list.appendChild(same);
    }
    versionsDiffMore.hidden = hiddenCount === 0;
    versionsDiffMore.textContent = tr('projectList.versionsMore').replace('{count}', String(hiddenCount));
  }
  function publishVersionRestoreReceipt(projectId, versionId, data){
    if(data?.project_id !== projectId || data.version_id !== versionId
      || !Number.isSafeInteger(versionId) || versionId < 1
      || !Number.isSafeInteger(data.revision) || data.revision < 1
      || typeof BroadcastChannel !== 'function') return;
    // The server's restore broadcast is authoritative; this adds its snapshot label for sibling tabs.
    let channel;
    try {
      channel = new BroadcastChannel('studio-api');
      channel.postMessage({type:'canvas_updated', canvas_id:projectId, source:'version_restore',
        version_restore_revision:data.revision, restored_version_id:versionId});
    } catch(error) {
      // #348/#611: the server notice still locks the canvas if the optional label cannot cross tabs.
      console.warn('[project-list] 无法广播回滚版本编号：', error);
    } finally {
      channel?.close();
    }
  }
  versionsRestoreButton.addEventListener('click', async () => {
    const session = versionsSession;
    const diff = session?.diff;
    if(!diff?.canRestore || !isCurrentVersionDiff(session, diff) || versionsRestoreButton.hidden || versionsRestoreButton.disabled) return;
    versionsRestoreButton.disabled = true;
    versionsRestoreButton.textContent = tr('projectList.versionsRestoring');
    versionsRestoreError.textContent = '';
    try {
      const response = await fetch(versionsApiUrl(session.projectId, `/${encodeURIComponent(diff.versionId)}/restore`), {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(diff.restoreIntent),
      });
      const data = await response.json().catch(() => ({}));
      if(response.ok) publishVersionRestoreReceipt(session.projectId, diff.versionId, data);
      if(!isCurrentVersionDiff(session, diff)) return;
      if(response.status === 409){
        diff.canRestore = false;
        versionsRestoreButton.hidden = true;
        throw new Error(tr('projectList.versionsRestoreRepreview'));
      }
      if(!response.ok) throw new Error(String(data.detail || tr('projectList.versionsRestoreFailed')));
      diff.canRestore = false;
      const preId = data.pre_restore_version_id;
      versionsConfirmArea.hidden = true;
      versionsRestoreButton.hidden = true;
      const done = document.createElement('p');
      done.className = 'versions-diff-summary';
      done.textContent = typeof preId === 'number'
        ? tr('projectList.versionsRestoreDone').replace('{id}', String(preId))
        : tr('projectList.versionsRestoreDoneNoPre');
      versionsDiffList.replaceChildren(done);
      await Promise.all([loadVersionsList(session), load()]);
    } catch(error){
      if(!isCurrentVersionDiff(session, diff)) return;
      versionsRestoreError.textContent = reportFailure(error, 'projectList.versionsRestoreFailed');
    } finally {
      if(isCurrentVersionDiff(session, diff) && !versionsRestoreButton.hidden){
        versionsRestoreButton.disabled = false;
        versionsRestoreButton.textContent = tr('projectList.versionsRestoreConfirm');
      }
    }
  });
  document.getElementById('closeVersions').addEventListener('click', () => versionsDialog.close());
  versionsDialog.addEventListener('close', () => {
    if(versionsDialog.open) return;
    const session = versionsSession;
    versionsSession = null;
    if(session && !library.hidden && document.activeElement === document.body){
      focusCard(grid, session.projectId, '.project-more', gridCreate);
    }
  });
  refreshLibrary();
})();
