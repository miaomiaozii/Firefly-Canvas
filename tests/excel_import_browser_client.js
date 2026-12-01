(async () => {
  const params = new URLSearchParams(location.search);
  const projectId = params.get('project') || '';
  const checkpointKey = `excel-import-browser:${projectId}`;
  const result = JSON.parse(sessionStorage.getItem(checkpointKey) || 'null') || {
    kind: 'final', result_id: `excel-import-${crypto.randomUUID()}`, assertions: [], errors: [],
  };
  const resume = result.refresh;
  sessionStorage.removeItem(checkpointKey);

  const check = (name, condition, detail) => {
    const item = {name, pass: Boolean(condition)};
    if (detail !== undefined) item.detail = typeof detail === 'string' ? detail : JSON.stringify(detail);
    result.assertions.push(item);
    if (!item.pass) result.errors.push(item);
  };
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function waitFor(name, predicate, timeout = 30000) {
    const deadline = Date.now() + timeout;
    let last;
    while (Date.now() < deadline) {
      try {
        const value = await predicate();
        if (value) return value;
      } catch (error) {
        last = error.message;
      }
      await sleep(100);
    }
    throw new Error(`等待 ${name} 超时${last ? `: ${last}` : ''}`);
  }
  window.addEventListener('error', event => {
    if (event.error?.message) result.errors.push(event.error.message);
  });
  window.addEventListener('unhandledrejection', event => result.errors.push(String(event.reason?.message || event.reason)));

  const bytes = name => Uint8Array.from(atob(params.get(name) || ''), c => c.charCodeAt(0));
  const xlsxType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
  const xlsx = new File([bytes('xlsx')], 'fixture.xlsx', {type: xlsxType});
  const png = new File([bytes('png')], 'prior-image.png', {type: 'image/png'});
  const editedText = '复导入前通过提示词节点编辑的内容';
  const projectUrl = `/api/project-library/${encodeURIComponent(projectId)}`;
  const expandPath = '/api/excel/expand-plan';
  const overlay = () => document.getElementById('excel-preview-overlay');
  const expandButton = () => overlay()?.querySelector('.excel-btn-primary:not(:disabled)');
  const nodeElement = id => document.querySelector(`#world .image-node[data-id="${CSS.escape(id)}"]`);
  const domIds = () => [...document.querySelectorAll('#world .image-node[data-id]')].map(el => el.dataset.id);
  const sorted = items => JSON.stringify([...items].sort());
  const sameIds = (now, expected) => sorted(now) === sorted(expected);
  const nodeIds = canvas => canvas.nodes.map(node => node.id);
  const edgeIds = canvas => canvas.connections.map(edge => edge.id);
  const findNode = (canvas, id) => canvas.nodes.find(node => node.id === id);
  const mediaPath = assetId => `${projectUrl}/media/${encodeURIComponent(assetId)}`;
  const hasPriorEdit = (canvas, {promptId, imageId, assetId}) => {
    const media = findNode(canvas, imageId)?.images || [];
    return findNode(canvas, promptId)?.text === editedText && media.length === 1 && media[0].asset_id === assetId;
  };
  const sameCanvasIds = (canvas, ids, edges) => sameIds(nodeIds(canvas), ids) && sameIds(edgeIds(canvas), edges);
  const putFile = (file, target = document.getElementById('shell')) => {
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(file);
    target.dispatchEvent(new DragEvent('drop', {dataTransfer, bubbles: true, cancelable: true}));
  };
  const parseWorkbook = file => {
    const form = new FormData();
    form.append('file', file);
    return fetch('/api/excel/import-plan', {method: 'POST', body: form});
  };
  async function readCanvas() {
    const response = await fetch(projectUrl, {cache: 'no-store'});
    if (!response.ok) throw new Error(`读取项目画布失败: HTTP ${response.status}`);
    return (await response.json()).canvas;
  }
  function expectedImport(request) {
    const key = JSON.parse(request.body).import_key;
    const namespace = key.replaceAll('-', '');
    if (!/^[0-9a-f]{32}$/.test(namespace)) throw new Error(`意外的 import_key: ${key}`);
    const tasks = [1, 2, 3].map(index => `excel-${namespace}-${index}`);
    return {
      key, tasks,
      ids: tasks.flatMap(task => [`${task}-prompt`, `${task}-image`]),
      edges: tasks.map(task => `${task}-prompt-${task}-image`),
    };
  }
  function checkImport(label, canvas, expected, receipt) {
    const nodes = canvas.nodes.filter(node => expected.ids.includes(node.id));
    check(`${label}：命名空间节点、任务及边一致`,
      sameIds(receipt.node_ids, expected.ids) && sameIds(receipt.edge_ids, expected.edges)
      && sameIds(nodes.map(node => node.excel_task_id), expected.tasks.flatMap(task => [task, task]))
      && expected.tasks.every(task => canvas.connections.some(edge => edge.id === `${task}-prompt-${task}-image`
        && edge.from === `${task}-prompt` && edge.to === `${task}-image`)),
      {key: expected.key, revision: receipt.revision, nodes: receipt.node_ids, edges: receipt.edge_ids});
  }
  async function openPreview() {
    putFile(xlsx);
    return waitFor('导入预览的展开按钮', expandButton);
  }
  async function verifyReload(prior) {
    check('实际重载画布文档', performance.getEntriesByType('navigation')[0]?.type === 'reload');
    const saved = await readCanvas();
    check('刷新后服务器只保留首批节点和连接', sameCanvasIds(saved, prior.ids, prior.edges),
      {revision: saved.revision, nodes: nodeIds(saved), edges: edgeIds(saved)});
    check('刷新后仅渲染首批节点，且提示词为用户编辑后的内容', sameIds(domIds(), prior.ids)
      && nodeElement(prior.promptId)?.querySelector('.prompt-node-text')?.value === editedText, domIds());
    check('刷新后旧图片节点仍绑定同一项目素材', hasPriorEdit(saved, prior), prior.assetId);
    const path = mediaPath(prior.assetId);
    const image = await waitFor('刷新后旧节点的项目图片解码', () => [...(nodeElement(prior.imageId)?.querySelectorAll('img') || [])]
      .find(img => img.complete && img.naturalWidth > 0 && new URL(img.src).pathname.startsWith(path)));
    const response = await fetch(path, {cache: 'no-store'});
    const preserved = new Uint8Array(await response.arrayBuffer());
    const original = bytes('png');
    check('刷新后的旧节点显示项目图片，原始 PNG 字节不变', response.ok
      && response.headers.get('Content-Type')?.startsWith('image/png')
      && preserved.length === original.length && preserved.every((byte, index) => byte === original[index]),
      {assetId: prior.assetId, dimensions: `${image.naturalWidth}x${image.naturalHeight}`, bytes: preserved.length});
    result.persisted = {...prior, editedText};
  }

  try {
    await waitFor('画布加载', () => typeof canvasLoadReady !== 'undefined' && canvasLoadReady);
    if (resume) {
      await verifyReload(resume);
    } else {
      putFile(new File(['not excel'], 'notes.txt', {type: 'text/plain'}));
      await sleep(300);
      check('非 xlsx 文件不打开预览浮层', !overlay());

      const corrupt = new File([new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0, 1])], 'corrupt.xlsx', {type: xlsxType});
      putFile(corrupt);
      const toast = await waitFor('损坏工作簿错误提示', () => document.querySelector('.excel-toast-error'));
      check('损坏 xlsx 不打开预览浮层并提示解析失败', !overlay() && /Excel 解析失败/.test(toast.textContent));
      const badResponse = await parseWorkbook(corrupt);
      check('损坏 xlsx API 返回 400 并提示解析失败', badResponse.status === 400 && /Excel 解析失败/.test(await badResponse.text()));
      check('非 xlsx 文件名 API 返回 400', (await parseWorkbook(new File(['x'], 'data.csv'))).status === 400);
      const empty = await fetch(expandPath, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({project_id: projectId, plan: {project_id: projectId, tasks: []}}),
      });
      check('空任务计划展开被拒绝且未产生节点', empty.status === 400 && sameCanvasIds(await readCanvas(), [], []));

      const planResponse = await parseWorkbook(xlsx);
      check('本地 import-plan 返回 200', planResponse.status === 200);
      const plan = await planResponse.json();
      check('Plan IR 仍使用 3 个工作簿内任务 ID', sameIds(plan.tasks.map(task => task.task_id), ['excel_1', 'excel_2', 'excel_3']));
      const sections = plan.tasks.map(task => task.section);
      check('Plan IR 含主图方案与 A+ 分组', sections.includes('主图方案') && sections.some(section => section.startsWith('高级A+')), sections);

      const expandRequests = [];
      const realFetch = window.fetch;
      let loseResponse = false;
      // Discard one real, successful response after the server commits; never mock a canvas or receipt.
      window.fetch = async (url, options) => {
        if (url !== expandPath || options?.method !== 'POST') return realFetch(url, options);
        const call = {body: options.body, lost: loseResponse};
        loseResponse = false;
        expandRequests.push(call);
        const response = await realFetch(url, options);
        if (response.ok) {
          call.receipt = await response.clone().json();
          if (call.lost) throw new TypeError('Excel browser QA: expand response lost after commit');
        }
        return response;
      };

      let prior;
      try {
        const firstButton = await openPreview();
        const stats = overlay().querySelector('.excel-preview-stats');
        check('拖放工作簿打开真实预览，显示 3 项任务', stats?.querySelector('.stat-value')?.textContent === '3', stats?.innerText);
        firstButton.click();
        const firstCall = await waitFor('首次展开响应', () => expandRequests[0]?.receipt && expandRequests[0]);
        const first = expectedImport(firstCall);
        await waitFor('首次展开收起预览并渲染 6 个节点', () => !overlay() && sameIds(domIds(), first.ids));
        const initial = await readCanvas();
        check('首次导入仅创建 6 个界面节点、3 条连接', sameCanvasIds(initial, first.ids, first.edges)
          && firstCall.receipt.replayed === false, {nodes: domIds(), edges: edgeIds(initial)});
        checkImport('首次导入', initial, first, firstCall.receipt);

        prior = {ids: first.ids, edges: first.edges, promptId: first.ids[0], imageId: first.ids[1]};
        const textarea = nodeElement(prior.promptId).querySelector('.prompt-node-text');
        const initialText = textarea.value;
        textarea.focus();
        textarea.value = editedText;
        textarea.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: editedText}));
        textarea.blur();
        putFile(png, nodeElement(prior.imageId));
        const edited = await waitFor('真实提示词输入及 PNG 拖放保存到首批节点', async () => {
          const canvas = await readCanvas();
          const assetId = findNode(canvas, prior.imageId)?.images?.[0]?.asset_id;
          return assetId && hasPriorEdit(canvas, {...prior, assetId}) && {canvas, assetId};
        });
        prior.assetId = edited.assetId;
        check('通过节点 textarea input 和节点文件 drop 持久化旧提示词与项目图片', initialText !== editedText
          && sameCanvasIds(edited.canvas, prior.ids, prior.edges), {prompt: editedText, assetId: prior.assetId});

        const secondButton = await openPreview();
        loseResponse = true;
        secondButton.click();
        const retryButton = await waitFor('已提交但丢失响应后的真实重试按钮', () => {
          const button = expandButton();
          return button?.textContent === '重试展开' && button;
        });
        const lost = expandRequests[1];
        const second = expectedImport(lost);
        const allIds = [...first.ids, ...second.ids];
        const allEdges = [...first.edges, ...second.edges];
        const committed = await readCanvas();
        check('复导入使用新键，丢失响应前真实服务器已保留两批内容', lost.lost && lost.receipt?.replayed === false
          && first.key !== second.key && sameCanvasIds(committed, allIds, allEdges) && hasPriorEdit(committed, prior),
          {keys: [first.key, second.key], revision: committed.revision});
        retryButton.click();
        const retry = await waitFor('重试的服务端回执', () => expandRequests[2]?.receipt && expandRequests[2]);
        await waitFor('重试后真实画布渲染两批节点', () => !overlay() && sameIds(domIds(), allIds));
        const afterRetry = await readCanvas();
        check('重试发送完全相同的请求和键，只重放回执，不创建第三批', expandRequests.length === 3
          && lost.body === retry.body && retry.receipt.replayed === true && retry.receipt.revision === lost.receipt.revision
          && sameIds(retry.receipt.node_ids, lost.receipt.node_ids) && sameIds(retry.receipt.edge_ids, lost.receipt.edge_ids)
          && sameCanvasIds(afterRetry, allIds, allEdges) && hasPriorEdit(afterRetry, prior),
          {key: second.key, replayed: retry.receipt.replayed, revision: retry.receipt.revision, nodes: nodeIds(afterRetry).length});
        checkImport('复导入', afterRetry, second, retry.receipt);
      } finally {
        window.fetch = realFetch;
      }

      const undoButton = await waitFor('工具栏真实撤销按钮可用', () => document.querySelector('#smartUndoButton:not(:disabled)'));
      undoButton.click();
      await waitFor('单次撤销后画布只剩首批节点', () => sameIds(domIds(), prior.ids));
      const undone = await waitFor('撤销保存后只剩首批节点和连接', async () => {
        const canvas = await readCanvas();
        return sameCanvasIds(canvas, prior.ids, prior.edges) && canvas;
      });
      check('单次工具栏撤销仅移除复导入节点和边，旧编辑与素材引用不变', hasPriorEdit(undone, prior),
        {revision: undone.revision, nodes: nodeIds(undone).length, edges: edgeIds(undone).length, assetId: prior.assetId});
      await waitFor('确认撤销版本已经落盘', async () => {
        const response = await fetch(`${projectUrl}/save-status`, {cache: 'no-store'});
        const status = await response.json();
        return response.ok && status.saved && status.saved_revision >= undone.revision;
      });
      result.refresh = prior;
      sessionStorage.setItem(checkpointKey, JSON.stringify(result));
      location.reload();
      return;
    }
  } catch (error) {
    result.errors.push(error.stack || String(error));
  }
  await fetch('/__conversation_browser_results', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({...result, pass: result.assertions.length > 0 && result.errors.length === 0}),
  });
})();
