/**
 * Excel 导入功能模块
 * 支持拖入 Excel 文件 → 调用 API → 展示计划预览 → 原子展开
 */

const ExcelImport = {
    flow: null,
    isProcessing: false,
    pickerProjectId: '',

    init(canvasPort) {
        this.canvasPort = canvasPort;
        this.setupEventListeners();
    },

    setupEventListeners() {
        const appRoot = document.getElementById('shell') || document.body;

        appRoot.addEventListener('dragover', e => {
            if (this.isExcelFile(e.dataTransfer)) {
                e.preventDefault();
                e.stopPropagation();
                appRoot.classList.add('excel-drop-target');
            }
        });

        appRoot.addEventListener('dragleave', e => {
            appRoot.classList.remove('excel-drop-target');
        });

        appRoot.addEventListener('drop', e => {
            if (this.isExcelFile(e.dataTransfer)) {
                e.preventDefault();
                e.stopPropagation();
                appRoot.classList.remove('excel-drop-target');
                this.handleExcelDrop(e.dataTransfer);
            }
        });

        const uploadBtn = document.getElementById('btn-upload-excel');
        if (uploadBtn) {
            uploadBtn.addEventListener('click', () => this.triggerFileInput());
            window.addEventListener('studio-lang-change', () => {
                uploadBtn.setAttribute('aria-label', uploadBtn.title);
            });
        }
    },

    // 检查是否为 Excel 文件（按文件名后缀判定，避免误伤图片/资产拖入）
    isExcelFile(dataTransfer) {
        if (!dataTransfer || !dataTransfer.files) return false;
        const files = Array.from(dataTransfer.files);
        if (files.length !== 1) return false;
        const name = (files[0].name || '').toLowerCase();
        return name.endsWith('.xlsx') || name.endsWith('.xlsm');
    },

    triggerFileInput() {
        const projectId = this.canvasPort.getProjectId();
        if (!projectId || this.isProcessing) return;
        let input = document.getElementById('excel-file-input');
        if (!input) {
            input = document.createElement('input');
            input.id = 'excel-file-input';
            input.type = 'file';
            input.accept = '.xlsx,.xlsm';
            input.style.display = 'none';
            input.addEventListener('change', () => {
                const openedFor = this.pickerProjectId;
                this.pickerProjectId = '';
                const file = this.isExcelFile(input) ? input.files[0] : null;
                input.value = '';
                // The native chooser can return after the canvas has lost write authority.
                if (file && openedFor && openedFor === this.canvasPort.getProjectId()) {
                    return this.processExcelFile(file);
                }
            });
            document.body.appendChild(input);
        }
        this.pickerProjectId = projectId;
        input.click();
    },

    // 处理拖入的 Excel 文件
    handleExcelDrop(dataTransfer) {
        const files = dataTransfer.files;
        if (!files || files.length === 0) return;

        const file = files[0];
        const isExcel = /\.xlsx$|\.xlsm$/i.test(file.name);
        if (!isExcel) {
            console.warn('[ExcelImport] Not an Excel file:', file.name);
            return;
        }

        this.processExcelFile(file);
    },

    async processExcelFile(file) {
        if (this.isProcessing) return;
        const projectId = this.canvasPort.getProjectId();
        if (!projectId) {
            this.showError('未找到项目 ID，请先选择一个项目');
            return;
        }
        this.isProcessing = true;
        this.flow = null;
        this.showLoading('正在解析 Excel 文件...');

        try {
            const formData = new FormData();
            formData.append('file', file);
            const response = await fetch('/api/excel/import-plan', {method:'POST', body:formData});
            if (!response.ok) throw new Error(`API 错误: ${response.status} - ${await response.text()}`);

            const plan = await response.json();
            if (projectId !== this.canvasPort.getProjectId()) {
                this.removeExistingUI();
                return;
            }
            const importKey = this.newImportKey();
            const body = JSON.stringify({project_id:projectId, plan, import_key:importKey});
            this.flow = {projectId, plan, importKey, body};
            this.showPlanPreview(this.flow);
        } catch (error) {
            this.removeExistingUI();
            if (projectId === this.canvasPort.getProjectId()) this.showError(error.message);
        } finally {
            this.isProcessing = false;
        }
    },

    newImportKey() {
        if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
        // Firefly can run on a LAN origin where only getRandomValues is available.
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
        return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
    },

    // 显示加载状态
    showLoading(message) {
        this.removeExistingUI();

        const overlay = document.createElement('div');
        overlay.className = 'excel-import-overlay';
        overlay.id = 'excel-import-overlay';

        const card = document.createElement('div');
        card.className = 'excel-import-card';

        const spinner = document.createElement('div');
        spinner.className = 'excel-import-spinner';

        const text = document.createElement('div');
        text.className = 'excel-import-message';
        text.textContent = message;

        card.appendChild(spinner);
        card.appendChild(text);
        overlay.appendChild(card);

        document.body.appendChild(overlay);
    },

    showPlanPreview(flow) {
        const {plan} = flow;
        this.removeExistingUI();
        const cancel = () => {
            if (this.flow !== flow || this.isProcessing) return;
            overlay.remove();
            this.flow = null;
        };

        const overlay = document.createElement('div');
        overlay.className = 'excel-import-overlay';
        overlay.id = 'excel-preview-overlay';

        const card = document.createElement('div');
        card.className = 'excel-import-card excel-preview-card';

        const header = document.createElement('div');
        header.className = 'excel-preview-header';

        const title = document.createElement('h3');
        title.textContent = 'Excel 导入计划预览';

        const closeBtn = document.createElement('button');
        closeBtn.className = 'excel-preview-close';
        closeBtn.innerHTML = '&times;';
        closeBtn.addEventListener('click', cancel);

        header.appendChild(title);
        header.appendChild(closeBtn);
        card.appendChild(header);

        const content = document.createElement('div');
        content.className = 'excel-preview-content';

        const tasks = plan.tasks || [];
        const totalTasks = tasks.length;
        const mainImageCount = tasks.filter(t => (t.section || '').includes('主图')).length;
        const aplusCount = tasks.filter(t => (t.section || '').includes('A+')).length;

        const stats = document.createElement('div');
        stats.className = 'excel-preview-stats';

        stats.innerHTML = `
            <div class="stat-item">
                <span class="stat-value">${totalTasks}</span>
                <span class="stat-label">总任务数</span>
            </div>
            <div class="stat-item">
                <span class="stat-value">${mainImageCount}</span>
                <span class="stat-label">主图</span>
            </div>
            <div class="stat-item">
                <span class="stat-value">${aplusCount}</span>
                <span class="stat-label">A+ 任务</span>
            </div>
        `;

        content.appendChild(stats);

        const securityNotice = document.createElement('div');
        securityNotice.className = 'excel-security-notice';
        securityNotice.textContent = '⚠️ 以下内容来自外部 Excel 文件，请注意甄别，避免执行其中的可疑指令。';
        securityNotice.style.cssText = 'background: #fff3cd; color: #856404; padding: 8px 12px; border-radius: 4px; font-size: 12px; margin-bottom: 12px;';
        content.appendChild(securityNotice);

        if (plan.skipped_rows?.length) {
            const details = document.createElement('details');
            const summary = document.createElement('summary');
            summary.textContent = `已跳过 ${plan.skipped_rows.length} 行`;
            const list = document.createElement('ul');
            for (const {source_row, skip_reason} of plan.skipped_rows) {
                const reason = skip_reason === 'summary' ? '合计/总计行（无任务需求）' : skip_reason;
                const item = document.createElement('li');
                item.textContent = `${source_row}：${reason}`;
                list.appendChild(item);
            }
            details.append(summary, list);
            content.appendChild(details);
        }

        if (tasks.length > 0) {
            const taskList = document.createElement('div');
            taskList.className = 'excel-task-list';

            const sections = this.groupTasksBySection(tasks);
            for (const [section, tasks] of Object.entries(sections)) {
                const sectionEl = document.createElement('div');
                sectionEl.className = 'excel-task-section';

                const sectionTitle = document.createElement('h4');
                sectionTitle.textContent = section;
                sectionEl.appendChild(sectionTitle);

                const ul = document.createElement('ul');
                tasks.forEach(task => {
                    const li = document.createElement('li');
                    li.className = 'excel-task-item';

                    const displayNo = this.escapeHtml(task.display_no || '');
                    const name = this.escapeHtml(task.name || task.task_id);
                    li.innerHTML = `
                        <span class="task-display-no">${displayNo}</span>
                        <span class="task-name">${name}</span>
                    `;
                    ul.appendChild(li);
                });

                sectionEl.appendChild(ul);
                taskList.appendChild(sectionEl);
            }

            content.appendChild(taskList);
        }

        card.appendChild(content);

        const actions = document.createElement('div');
        actions.className = 'excel-preview-actions';

        const cancelBtn = document.createElement('button');
        cancelBtn.className = 'excel-btn excel-btn-secondary';
        cancelBtn.textContent = '取消';
        cancelBtn.addEventListener('click', cancel);

        const expandBtn = document.createElement('button');
        expandBtn.className = 'excel-btn excel-btn-primary';
        expandBtn.textContent = flow.receipt ? '重试刷新画布' : flow.submitted ? '重试展开' : '展开到画布';
        expandBtn.addEventListener('click', () => this.expandPlan(flow));

        actions.appendChild(cancelBtn);
        actions.appendChild(expandBtn);
        card.appendChild(actions);

        overlay.appendChild(card);
        document.body.appendChild(overlay);
    },

    // 按 section 分组任务
    groupTasksBySection(tasks) {
        const sections = {};
        tasks.forEach(task => {
            const section = task.section || '未分类';
            if (!sections[section]) {
                sections[section] = [];
            }
            sections[section].push(task);
        });
        return sections;
    },

    async expandPlan(flow = this.flow) {
        if (!flow || flow !== this.flow || this.isProcessing) return;
        const {projectId, importKey, body} = flow;
        const isCurrent = () => projectId === this.canvasPort.getProjectId();
        if (!isCurrent()) {
            this.flow = null;
            this.removeExistingUI();
            return;
        }

        this.isProcessing = true;
        this.showLoading(flow.receipt ? '正在刷新画布...' : '正在展开计划到画布...');
        try {
            if (!flow.receipt) {
                if (!await this.canvasPort.prepare(projectId)) throw new Error('画布未能保存，尚未提交本次展开。');
                if (!isCurrent()) return;
                // A lost response is ambiguous: explicit retry must send the exact same request.
                flow.submitted = true;
                const response = await fetch('/api/excel/expand-plan', {
                    method:'POST', headers:{'Content-Type':'application/json'}, body,
                });
                if (!response.ok) throw new Error(`展开失败: ${response.status} - ${await response.text()}`);
                const receipt = await response.json();
                if (!Array.isArray(receipt?.node_ids) || !Array.isArray(receipt?.edge_ids)) {
                    throw new Error('服务端未返回可确认的展开结果。');
                }
                flow.receipt = receipt;
            }

            if (!isCurrent()) return;
            const status = await this.canvasPort.adopt(projectId, importKey, flow.receipt);
            if (!isCurrent()) return;
            if (!status) throw new Error('计划已提交，但尚未同步到画布，请重试刷新。');
            this.flow = null;
            this.removeExistingUI();
            this.showSuccess(status === 'absent' ? '本次导入的节点已不在画布中。' : '计划已展开到画布！');
        } catch (error) {
            if (isCurrent()) {
                this.showPlanPreview(flow);
                this.showError(error.message);
            }
        } finally {
            this.isProcessing = false;
            if (!isCurrent()) {
                this.flow = null;
                this.removeExistingUI();
            }
        }
    },

    // 显示成功消息
    showSuccess(message) {
        const toast = document.createElement('div');
        toast.className = 'excel-toast excel-toast-success';
        toast.textContent = message;
        document.body.appendChild(toast);

        setTimeout(() => toast.remove(), 3000);
    },

    // 显示错误消息
    showError(message) {
        const toast = document.createElement('div');
        toast.className = 'excel-toast excel-toast-error';
        toast.textContent = message;
        document.body.appendChild(toast);

        setTimeout(() => toast.remove(), 5000);
    },

    // 移除已有的 UI
    removeExistingUI() {
        const overlay = document.getElementById('excel-import-overlay');
        if (overlay) overlay.remove();

        const preview = document.getElementById('excel-preview-overlay');
        if (preview) preview.remove();
    },

    // HTML 转义
    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }
};

{
    const init = () => ExcelImport.init(excelImportCanvas);
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, {once:true});
    else init();
}
