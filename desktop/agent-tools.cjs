'use strict';
// Tools the chat model may call. Reads stay inside project, conversation, and CAD output folders; writes and CAD runs need approval.
const fs = require('node:fs/promises');
const path = require('node:path');

const TEXT_LIMIT = 60_000;
const EXTRACT = new Set(['.docx', '.xlsx', '.pptx', '.dxf', '.dwg', '.sldprt', '.sldasm']);
const PHOTO_EXTS = ['.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff'];
const CAD = {
  sw_to_cad: ['.sldprt', '.sldasm'],
  cad_to_sw: ['.dwg', '.dxf', '.pdf', ...PHOTO_EXTS]
};
const object = (properties, required = []) => ({ type: 'object', properties, required, additionalProperties: false });
const fn = (name, description, parameters) => ({ type: 'function', function: { name, description, parameters } });

const DEFINITIONS = [
  fn('list_files', '列出项目文件夹、对话文件夹或任务输出文件夹中的文件。path 可省略，或填相对路径、绝对路径。',
    object({ path: { type: 'string', description: '要列出的文件夹' } })),
  fn('read_file', '读取文本、代码、JSON、Word、Excel、PowerPoint 文件，或读取 DXF、DWG、SLDPRT、SLDASM 的 CAD 摘要。',
    object({ path: { type: 'string' }, offset: { type: 'integer', description: '从第几个字符开始，默认 0' } }, ['path'])),
  fn('cad_status', '检查本机 SolidWorks 和 AutoCAD 是否已安装、是否已连接。', object({})),
  fn('split_pdf_sheets', '将多页或多件拼版图纸 PDF 自动按图框网格拆分为独立单件矢量 PDF，并输出拆分清单.json。需要用户批准。',
    object({
      path: { type: 'string', description: '源 PDF 文件路径' },
      output_dir: { type: 'string', description: '输出目录（可省略，默认输出到源 PDF 同级或对话文件夹下的单件拆分目录）' },
      pages: { type: 'array', items: { type: 'integer', minimum: 1 }, description: '可选：仅拆分指定 1-based 页码列表；省略则拆分全部页' }
    }, ['path'])),
  fn('inspect_pdf_sheets', '并行视觉识读单个 PDF、多页 PDF 或整个拆分目录中的所有单件 PDF，自动分类题面/总装配图（提取完整 BOM 明细表与装配关系）/零件图（标注零件序号与名称），并输出图纸索引.json。',
    object({
      dir: { type: 'string', description: '拆分输出目录（推荐：一次性并发识读目录下全部单件 PDF）' },
      path: { type: 'string', description: '单个 PDF 文件路径（与 dir/files 三选一）' },
      pages: { type: 'array', items: { type: 'integer', minimum: 1 }, description: '仅搭配 path 使用：要识读的 1-based 页码列表' },
      files: { type: 'array', items: { type: 'string' }, minItems: 1, maxItems: 32, description: '要并发识读的 PDF 文件路径列表' },
      max_workers: { type: 'integer', minimum: 1, maximum: 6, description: '并发视觉子智能体数量（默认 4）' }
    })),
  fn('run_parallel_part_agents', '派生并行零件子智能体池：多个子智能体同步执行各零件的六阶段视觉识图与矢量配准，并通过 SolidWorks 流水线队列自动完成全部零件原生建模、重开核验并汇总每个零件的 .SLDPRT 与基准接口卡片。单件失败不阻塞其余子智能体。需要用户批准。',
    object({
      tasks: {
        type: 'array', minItems: 1, maxItems: 24,
        description: '并行零件任务列表',
        items: object({
          source: { type: 'string', description: '单件 PDF、照片或 DWG/DXF 文件路径' },
          page: { type: 'integer', minimum: 1, description: 'PDF 物理页码（默认 1）' },
          item_no: { type: 'string', description: 'BOM 零件序号（如 "1"、"6"）' },
          label: { type: 'string', description: '零件名称/标签（如 "01_尾架体"）' },
          notes: { type: 'string', description: '该零件的接口尺寸依据备注' }
        }, ['source'])
      },
      output_dir: { type: 'string', description: '并行建模总输出目录（可省略，默认输出到项目/对话文件夹下的并行零件建模目录）' },
      max_workers: { type: 'integer', minimum: 1, maximum: 6, description: '并发识图子智能体数（默认 4）' }
    }, ['tasks'])),
  fn('run_cad_task', '运行单个标准化 CAD 任务（适合单个零件建模、补跑被阻塞件或模型出图）：cad_to_sw 支持 PDF（配 pdf_page）、照片或 DWG/DXF；sw_to_cad 由 SLDPRT/SLDASM 生成工程图。需要用户批准。',
    object({
      module: { type: 'string', enum: ['sw_to_cad', 'cad_to_sw'] },
      sources: { type: 'array', items: { type: 'string' }, minItems: 1, maxItems: 12 },
      pdf_page: { type: 'integer', minimum: 1, description: 'PDF 建模时的物理页码（从 1 开始，默认 1）' },
      notes: { type: 'string', description: '任务备注或已确认的接口尺寸依据（如“中心孔按装配接口 Ø12 建模”）' }
    }, ['module', 'sources'])),
  fn('inspect_part_plan', '回读单个已建模零件的标准化基准与装配接口卡片（局部原点、主轴方向、台阶/孔/槽/螺纹站位、重开体积与 .SLDPRT 路径）。',
    object({ path: { type: 'string', description: '零件任务文件夹、建模执行记录.json、执行报告.json 或 .SLDPRT 路径' } }, ['path'])),
  fn('inspect_all_part_plans', '一次性扫描整个并行建模输出目录，批量返回所有已核验零件的 .SLDPRT 路径与标准化基准接口卡片（供装配前汇总）。',
    object({ dir: { type: 'string', description: '建模输出根目录' } }, ['dir'])),
  fn('validate_assembly_manifest', '校验并编译 assembly_manifest 装配清单（支持 GB/T 标准件简写规格与 align/rot_xyz_deg 姿态，自动检查文件存在性、右手正交矩阵 det=+1 与重复/漏装）。',
    object({
      path: { type: 'string', description: '装配清单 JSON 文件路径（与 manifest 二选一）' },
      manifest: { type: 'object', description: '内联 assembly_manifest JSON 对象（与 path 二选一）' },
      check_files: { type: 'boolean', description: '是否检查每个 source .SLDPRT 文件是否存在，默认 true' }
    })),
  fn('build_assembly', '按已通过校验的 assembly_manifest 在 SolidWorks 中自动生成 GB/T 标准件、装入全部实例、执行原生干涉检测（自动区分螺纹副预期啮合与非预期碰撞）、保存无重建告警的 .SLDASM、导出 .stp 并重开核验。需要用户批准。',
    object({
      path: { type: 'string', description: '装配清单 JSON 文件路径（与 manifest 二选一）' },
      manifest: { type: 'object', description: '内联 assembly_manifest JSON 对象（与 path 二选一）' },
      output_dir: { type: 'string', description: '装配输出目录（可省略，默认输出到项目/对话文件夹下的装配交付目录）' }
    })),
  fn('run_staged_assembly', '【推荐】按「架构分批 → 逐批 3~5 件依次定位（共享前缀缓存）→ 清单预检 → SolidWorks 原生装配与干涉检测 → 碰撞局部微调」五阶段流水线自动完成多件总装配，彻底避免单轮超长思考或超时。需要用户批准。',
    object({
      parts_dir: { type: 'string', description: '已建模零件输出总目录' },
      output_dir: { type: 'string', description: '装配体输出目录（可省略，默认 parts_dir/装配交付）' },
      assembly_name: { type: 'string', description: '目标装配体名称（可选）' },
      assembly_pdf: { type: 'string', description: '总装配图 PDF 路径（可选）' },
      assembly_page: { type: 'integer', minimum: 1, description: '总装配图 PDF 页码（默认 1）' }
    }, ['parts_dir'])),
  fn('write_file', '在项目文件夹或对话文件夹中写入文本文件，例如装配清单 JSON、SolidWorks 宏或说明。需要用户批准。',
    object({ path: { type: 'string' }, content: { type: 'string' } }, ['path', 'content']))
];
const NEEDS_APPROVAL = new Set(['split_pdf_sheets', 'run_parallel_part_agents', 'run_cad_task', 'build_assembly', 'run_staged_assembly', 'write_file']);
const within = (root, file) => { const rel = path.relative(root, file); return !rel.startsWith('..') && !path.isAbsolute(rel); };

function createAgentTools({ engine, workspace, conversationFolder, taskOutputRoot = null, runCad }) {
  async function roots(job, { includeTaskOutput = false } = {}) {
    const list = [];
    const project = workspace.findProject(job.projectId);
    if (project) list.push({ name: '项目', folder: project.folder });
    const folder = conversationFolder(job.id);
    await fs.mkdir(folder, { recursive: true });
    list.push({ name: '对话文件夹', folder });
    if (includeTaskOutput && typeof taskOutputRoot === 'function') {
      const out = taskOutputRoot();
      if (out) {
        await fs.mkdir(out, { recursive: true }).catch(() => {});
        list.push({ name: '任务输出', folder: out });
      }
    }
    if (Array.isArray(job.extraRoots)) {
      for (const extra of job.extraRoots) {
        if (typeof extra === 'string' && path.isAbsolute(extra) && !list.some(r => within(r.folder, extra))) {
          list.push({ name: path.basename(extra) || '装配工作目录', folder: extra });
        }
      }
    }
    return list;
  }

  async function resolve(job, value = '', { exists = true, includeTaskOutput = false, mkdirParent = false } = {}) {
    const allowed = await roots(job, { includeTaskOutput });
    if (typeof value !== 'string' || value.length > 2048 || value.includes('\0')) throw new Error('路径无效。');
    const named = allowed.find(root => value === root.name || value.startsWith(`${root.name}/`) || value.startsWith(`${root.name}\\`));
    const target = path.resolve(named ? named.folder : allowed[0].folder, named ? value.slice(named.name.length).replace(/^[\\/]/, '') : value);
    let real = target;
    if (exists) real = await fs.realpath(target).catch(() => { throw new Error(`找不到 ${value || '文件夹'}。`); });
    else {
      const parent = path.dirname(target);
      if (mkdirParent) {
        if (!allowed.some(root => within(root.folder, target))) throw new Error('只能写入项目文件夹或这个对话的文件夹。');
        await fs.mkdir(parent, { recursive: true });
      }
      real = path.join(await fs.realpath(parent).catch(() => { throw new Error('目标文件夹不存在。'); }), path.basename(target));
    }
    if (!allowed.some(root => within(root.folder, real))) {
      throw new Error(includeTaskOutput ? '只能访问项目文件夹、对话文件夹或任务输出文件夹。' : '只能访问项目文件夹和这个对话的文件夹。');
    }
    return real;
  }

  async function resolveManifestArgs(job, args) {
    let file = null;
    let baseDir = null;
    if (args.path) {
      file = await resolve(job, args.path, { includeTaskOutput: true });
      baseDir = path.dirname(file);
    } else if (args.manifest && typeof args.manifest === 'object' && !Array.isArray(args.manifest)) {
      const allowed = await roots(job);
      baseDir = allowed[0].folder;
    } else {
      throw new Error('请提供装配清单的 path 或 manifest 对象。');
    }
    return { file, manifest: args.manifest, baseDir };
  }

  const handlers = {
    async list_files(job, args) {
      const allowed = await roots(job, { includeTaskOutput: true });
      if (!args.path) {
        return allowed.filter(root => root.name !== '任务输出')
          .map(root => `${root.name}：${root.folder}`).join('\n')
          + '\n（用 list_files 加文件夹名查看内容）';
      }
      const folder = await resolve(job, args.path, { includeTaskOutput: true });
      const entries = (await fs.readdir(folder, { withFileTypes: true })).slice(0, 300);
      const rows = await Promise.all(entries.map(async entry => {
        if (entry.isDirectory()) return `[文件夹] ${entry.name}`;
        const stat = await fs.stat(path.join(folder, entry.name)).catch(() => null);
        return `${entry.name}${stat ? `  ${Math.max(1, Math.round(stat.size / 1024))} KB` : ''}`;
      }));
      return `${folder}\n${rows.join('\n') || '（空文件夹）'}`;
    },
    async read_file(job, args) {
      const file = await resolve(job, args.path, { includeTaskOutput: true });
      const stat = await fs.stat(file);
      if (!stat.isFile()) throw new Error('这是文件夹，请用 list_files。');
      const ext = path.extname(file).toLowerCase();
      let text;
      if (EXTRACT.has(ext)) text = (await engine({ action: 'extract-text', file }, { timeout: 75_000 })).text;
      else {
        if (stat.size > 2_000_000) throw new Error('文本文件超过 2 MB，请指定更小的文件。');
        const buffer = await fs.readFile(file);
        if (buffer.includes(0)) throw new Error('这不是文本文件。图片和 PDF 请让用户作为附件发送。');
        text = buffer.toString('utf8');
      }
      const offset = Number.isInteger(args.offset) && args.offset > 0 ? args.offset : 0;
      const part = text.slice(offset, offset + TEXT_LIMIT);
      const more = text.length > offset + TEXT_LIMIT ? `\n…（共 ${text.length} 字符，可用 offset=${offset + TEXT_LIMIT} 继续读取）` : '';
      return `${file}\n${part}${more}`;
    },
    async cad_status() {
      const status = await engine({ action: 'cad-status' }, { timeout: 15_000 });
      return Object.entries(status).map(([name, row]) => `${name}：${{ connected: '已连接', idle: '已安装，未运行', missing: '未安装' }[row.state] || row.state}${row.version ? ` ${row.version}` : ''}`).join('\n');
    },
    async split_pdf_sheets(job, args, { signal, onProgress } = {}) {
      const file = await resolve(job, args.path, { includeTaskOutput: true });
      if (path.extname(file).toLowerCase() !== '.pdf') throw new Error('split_pdf_sheets 仅支持 PDF 文件。');
      const defaultOut = path.join((await roots(job))[0].folder, `${path.basename(file, path.extname(file))}_单件拆分`);
      const output = args.output_dir ? await resolve(job, args.output_dir, { exists: false, mkdirParent: true }) : defaultOut;
      const result = await engine({
        action: 'pdf-split-all', file, output,
        ...(Array.isArray(args.pages) && args.pages.length ? { pages: args.pages } : {})
      }, { timeout: 120_000, signal, progress: msg => onProgress?.(`${msg.label || ''}${msg.detail ? ` · ${msg.detail}` : ''}`) });
      const lines = [
        `拆分完成：共 ${result.page_count} 页，处理 ${result.processed_pages.length} 页，导出 ${result.total_sheets} 张单件 PDF`,
        `输出目录：${result.output_dir}`,
        `清单文件：${path.join(result.output_dir, '拆分清单.json')}`,
        ...result.pages.map(row => `- 第 ${row.page} 页（${row.multi_part ? `拼版 ${row.cell_count} 件` : '单页'}）：${row.files.map(f => path.basename(f)).join('、')}`)
      ];
      return lines.join('\n');
    },
    async inspect_pdf_sheets(job, args, { signal, onProgress } = {}) {
      const payload = { action: 'pdf-inspect-sheets', inference: job.inference };
      if (Number.isInteger(args.max_workers) && args.max_workers >= 1) payload.maxWorkers = Math.min(6, args.max_workers);
      if (args.dir) {
        payload.dir = await resolve(job, args.dir, { includeTaskOutput: true });
      } else if (Array.isArray(args.files) && args.files.length) {
        payload.files = await Promise.all(args.files.slice(0, 32).map(f => resolve(job, f, { includeTaskOutput: true })));
      } else if (args.path) {
        payload.file = await resolve(job, args.path, { includeTaskOutput: true });
        if (Array.isArray(args.pages) && args.pages.length) payload.pages = args.pages;
      } else {
        throw new Error('inspect_pdf_sheets 需要提供 dir、files 或 path。');
      }
      const res = await engine(payload, {
        timeout: 300_000, signal,
        timeoutMessage: '并行视觉识页超时，请减少单次页数或重试。',
        progress: msg => onProgress?.(`${msg.label || ''}${msg.detail ? ` · ${msg.detail}` : ''}`)
      });
      const lines = [
        `并行识页完成：共 ${res.total_sheets} 页（成功 ${res.succeeded}，失败 ${res.failed}，并发=${res.workers_used}，耗时 ${res.elapsed_seconds}s）`,
        `- 题面说明页：${res.cover_sheets.length} 页；总装配图页：${res.assembly_sheets.length} 页；单件零件图页：${res.part_sheets.length} 页`
      ];
      for (const row of res.cover_sheets) {
        lines.push(`\n[题面] ${row.name}（p${row.page}）：${row.title}\n  ${row.summary}`);
      }
      for (const row of res.assembly_sheets) {
        lines.push(`\n[总装配图] ${row.name}（p${row.page}）：${row.title}（比例 ${row.scale || '—'}）\n  摘要：${row.summary}`);
        if (row.bom?.length) {
          lines.push('  BOM 明细表：');
          for (const b of row.bom) lines.push(`    #${b.item} | ${b.name} | ${b.drawing_or_std || '—'} | 数量=${b.qty} | ${b.is_standard ? '标准件' : '非标件'}`);
        }
        if (row.assembly_relations?.length) {
          lines.push('  装配配合与接口：' + row.assembly_relations.join('；'));
        }
      }
      if (res.part_sheets.length) {
        lines.push('\n[单件零件图列表]');
        for (const row of res.part_sheets) {
          lines.push(`  - #${row.item_no || '?'} ${row.title || row.name} | ${row.file} (p${row.page}) | ${row.summary}`);
        }
      }
      for (const row of res.other_sheets) {
        lines.push(`  - [其他/失败] ${row.name}：${row.error || row.summary || row.sheet_type}`);
      }
      return lines.join('\n');
    },
    async run_parallel_part_agents(job, args, { signal, onProgress } = {}) {
      if (!Array.isArray(args.tasks) || !args.tasks.length) throw new Error('tasks 不能为空。');
      const tasks = await Promise.all(args.tasks.slice(0, 24).map(async item => ({
        source: await resolve(job, item.source, { includeTaskOutput: true }),
        ...(Number.isInteger(item.page) && item.page >= 1 ? { page: item.page } : {}),
        ...(item.item_no ? { item_no: String(item.item_no) } : {}),
        ...(item.label ? { label: String(item.label) } : {}),
        ...(item.notes ? { notes: String(item.notes).slice(0, 2000) } : {})
      })));
      const defaultOut = path.join((await roots(job))[0].folder, '并行零件建模');
      const output = args.output_dir ? await resolve(job, args.output_dir, { exists: false, mkdirParent: true }) : defaultOut;
      const res = await engine({
        action: 'parallel-part-modeling',
        tasks, output,
        inference: job.inference,
        ...(Number.isInteger(args.max_workers) && args.max_workers >= 1 ? { maxWorkers: Math.min(6, args.max_workers) } : {})
      }, {
        timeout: 1_200_000, signal,
        timeoutMessage: '并行零件建模超时，请检查 CAD 状态或拆分批次。',
        progress: msg => onProgress?.(`${msg.label || ''}${msg.detail ? ` · ${msg.detail}` : ''}`)
      });
      const lines = [
        `并行零件子智能体池完成：成功 ${res.succeeded}/${res.total} 件（并发=${res.workers_used}，耗时 ${res.elapsed_seconds}s，总目录：${res.output_root}）`,
        `汇总文件：${path.join(res.output_root, '并行建模汇总.json')}`
      ];
      for (const r of res.results) {
        if (r.ok) {
          lines.push(`- [完成] #${r.item_no || r.index} ${r.label} | ${r.coverage} | 体积 ${typeof r.volume_mm3 === 'number' ? r.volume_mm3.toFixed(1) : '?'} mm³ | ${r.part_file}`);
          if (r.datum_card) lines.push(`  基准接口：${JSON.stringify(r.datum_card.interfaces)}`);
          if (r.questions?.length) lines.push(`  备注：${r.questions.join('；')}`);
        } else {
          lines.push(`- [阻塞] #${r.item_no || r.index} ${r.label}（${r.stage}）：${r.error}`);
        }
      }
      return lines.join('\n');
    },
    async run_cad_task(job, args) {
      if (!CAD[args.module]) throw new Error('module 只能是 sw_to_cad 或 cad_to_sw。');
      const sources = await Promise.all((args.sources || []).map(source => resolve(job, source, { includeTaskOutput: true })));
      if (sources.some(source => !CAD[args.module].includes(path.extname(source).toLowerCase())))
        throw new Error(`文件类型与任务方向不符：${args.module === 'sw_to_cad' ? '需要 SLDPRT/SLDASM' : '需要 PDF/图纸图片/DWG/DXF'}。`);
      const ext0 = path.extname(sources[0]).toLowerCase();
      const isVisual = args.module === 'cad_to_sw' && (ext0 === '.pdf' || PHOTO_EXTS.includes(ext0));
      if (isVisual && sources.length !== 1) throw new Error('PDF 或照片建模每次请选择 1 个源文件。');
      const mode = isVisual ? 'models' : 'local';
      const pdfPage = ext0 === '.pdf' ? (Number.isInteger(args.pdf_page) && args.pdf_page >= 1 ? args.pdf_page : 1) : undefined;
      const done = await runCad({
        module: args.module, mode, sources, pdfPage,
        inference: isVisual ? job.inference : undefined,
        notes: String(args.notes || '').slice(0, 2000), projectId: job.projectId
      });
      const rows = (done.results || []).map(row => row.ok
        ? `${row.source}：完成（${row.coverage || row.state}），输出 ${row.folder}\n  ${(row.files || []).join('、')}${row.questions?.length ? `\n  备注：${row.questions.join('；')}` : ''}`
        : `${row.source}：未完成，${row.error}`);
      return `任务状态：${done.status}${done.error ? `，${done.error}` : ''}\n${rows.join('\n')}`;
    },
    async inspect_part_plan(job, args) {
      const target = await resolve(job, args.path, { includeTaskOutput: true });
      const card = await engine({ action: 'part-plan-inspect', file: target }, { timeout: 20_000 });
      return JSON.stringify(card, null, 2);
    },
    async inspect_all_part_plans(job, args) {
      const dir = await resolve(job, args.dir, { includeTaskOutput: true });
      const res = await engine({ action: 'batch-inspect-parts', dir }, { timeout: 30_000 });
      return JSON.stringify(res, null, 2);
    },
    async validate_assembly_manifest(job, args) {
      const { file, manifest, baseDir } = await resolveManifestArgs(job, args);
      const res = await engine({
        action: 'assembly-validate',
        ...(file ? { file } : { manifest }),
        baseDir,
        checkFiles: args.check_files !== false
      }, { timeout: 25_000 });
      const s = res.summary;
      const eb = s.estimated_bounding_box;
      const lines = [
        `装配清单校验通过：${s.assembly_name}（BOM ${s.bom_item_count} 项，总实例 ${s.instance_count} 个）`,
        `- 自制零件序号：${s.part_items.join(', ') || '无'}`,
        `- GB/T 标准件序号：${s.fastener_items.join(', ') || '无'}`,
        ...(eb ? [`- 预计总包络（mm）：${JSON.stringify(eb.envelope_mm)}（min=${JSON.stringify(eb.min_mm)}, max=${JSON.stringify(eb.max_mm)}）— 请与总装图总长/总宽/总高核对！`] : []),
        ...(s.warnings.length ? [`- 提示：${s.warnings.join('；')}`] : ['- 无告警，可直接调用 build_assembly 执行原生装配。'])
      ];
      return lines.join('\n');
    },
    async build_assembly(job, args, { signal, onProgress } = {}) {
      const { file, manifest, baseDir } = await resolveManifestArgs(job, args);
      const preferredBase = (typeof job.assemblyPartsDir === 'string' && path.isAbsolute(job.assemblyPartsDir))
        ? job.assemblyPartsDir : (await roots(job))[0].folder;
      const defaultOut = path.join(preferredBase, '装配交付');
      const output = args.output_dir ? await resolve(job, args.output_dir, { exists: false, includeTaskOutput: true, mkdirParent: true }) : defaultOut;
      const report = await engine({
        action: 'assembly-build',
        ...(file ? { file } : { manifest }),
        baseDir,
        output
      }, {
        timeout: 360_000, signal,
        timeoutMessage: 'SolidWorks 原生装配超时，请检查是否有待处理弹窗。',
        progress: msg => onProgress?.(`${msg.label || ''}${msg.detail ? ` · ${msg.detail}` : ''}`)
      });
      const isum = report.interference_summary || {};
      const lines = [
        `原生装配完成：${report.assembly_name}（BOM ${report.bom_item_count} 项，重开核验 ${report.instance_count} 实例，NeedsRebuild=${report.reopened_needs_rebuild}）`,
        `- 装配体：${report.sldasm}`,
        `- STEP：${report.stp}（${report.stp_bytes} bytes）`,
        ...(report.preview_bmp ? [`- 等轴测预览：${report.preview_bmp}`] : []),
        `- 重开总包络（mm）：${JSON.stringify(report.reopened_bounding_box?.envelope_mm)}（min=${JSON.stringify(report.reopened_bounding_box?.min_mm)}, max=${JSON.stringify(report.reopened_bounding_box?.max_mm)}）`,
        `- 干涉检测：共 ${isum.total_count ?? report.interference_count} 处（螺纹副预期啮合 ${isum.expected_thread_count ?? 0} 处，非预期碰撞 ${isum.unexpected_count ?? 0} 处）`,
        ...((isum.unexpected_interferences || []).map(row =>
          `  * 非预期碰撞：${(row.components || []).join(' ↔ ')}（${row.volume_mm3} mm³${row.origins_mm ? `，当前原点=${JSON.stringify(row.origins_mm)}` : ''}）`))
      ];
      return lines.join('\n');
    },
    async run_staged_assembly(job, args, { signal, onProgress } = {}) {
      const partsDir = await resolve(job, args.parts_dir, { includeTaskOutput: true });
      const output = args.output_dir
        ? await resolve(job, args.output_dir, { exists: false, includeTaskOutput: true, mkdirParent: true })
        : path.join(partsDir, '装配交付');
      const sheets = [];
      if (args.assembly_pdf) {
        const pdfPath = await resolve(job, args.assembly_pdf, { includeTaskOutput: true });
        sheets.push({ file: pdfPath, page: Number.isInteger(args.assembly_page) && args.assembly_page >= 1 ? args.assembly_page : 1 });
      }
      const summary = await engine({
        action: 'staged-assembly',
        partsDir,
        output,
        inference: job.inference,
        assemblySheets: sheets,
        assemblyName: typeof args.assembly_name === 'string' ? args.assembly_name : ''
      }, {
        timeout: 1_200_000, signal,
        timeoutMessage: '分阶段总装配超时，请检查模型接口或 SolidWorks 弹窗。',
        progress: msg => onProgress?.(`${msg.label || ''}${msg.detail ? ` · ${msg.detail}` : ''}`)
      });
      const isum = summary.interference_summary || {};
      const lines = [
        `分阶段总装配完成：${summary.assembly_name}（${summary.batch_count} 批次，BOM ${summary.bom_item_count} 项，${summary.instance_count} 实例，缓存命中率 ${summary.cache_stats?.hit_rate_pct ?? 0}%，耗时 ${summary.elapsed_seconds}s）`,
        `- 装配体：${summary.sldasm}`,
        `- STEP：${summary.stp}（${summary.stp_bytes} bytes）`,
        `- 装配清单：${summary.manifest_path}`,
        `- 重开总包络（mm）：${JSON.stringify(summary.reopened_bounding_box?.envelope_mm)}`,
        `- 干涉检测：螺纹副预期啮合 ${isum.expected_thread_count ?? 0} 处，非预期碰撞 ${isum.unexpected_count ?? 0} 处`
      ];
      return lines.join('\n');
    },
    async write_file(job, args) {
      if (typeof args.content !== 'string' || args.content.length > 400_000) throw new Error('内容过长。');
      const file = await resolve(job, args.path, { exists: false });
      await fs.writeFile(file, args.content, 'utf8');
      return `已写入 ${file}（${args.content.length} 字符）`;
    }
  };

  function describe(name, args) {
    if (name === 'run_cad_task') return `${args.module === 'sw_to_cad' ? '模型出图' : '图纸建模'}：${(args.sources || []).join('、')}${args.pdf_page ? `（第 ${args.pdf_page} 页）` : ''}`;
    if (name === 'split_pdf_sheets') return `拆分图纸 PDF：${args.path || ''}`;
    if (name === 'inspect_pdf_sheets') return `并行视觉识页：${args.dir || args.path || `${(args.files || []).length} 个 PDF`}`;
    if (name === 'run_parallel_part_agents') return `并行子智能体建模：${(args.tasks || []).length} 个零件`;
    if (name === 'inspect_part_plan') return `读取零件基准：${args.path || ''}`;
    if (name === 'inspect_all_part_plans') return `批量汇总零件基准：${args.dir || ''}`;
    if (name === 'validate_assembly_manifest') return `校验装配清单：${args.path || args.manifest?.assembly_name || ''}`;
    if (name === 'build_assembly') return `构建原生装配体：${args.path || args.manifest?.assembly_name || ''}`;
    if (name === 'run_staged_assembly') return `分阶段总装配：${args.parts_dir || ''}`;
    if (name === 'write_file') return `写入 ${args.path}（${String(args.content || '').length} 字符）`;
    return args.path ? `${name} ${args.path}` : name;
  }

  async function run(job, call, signal, onProgress) {
    let args;
    try { args = call.arguments ? JSON.parse(call.arguments) : {}; } catch { return { ok: false, output: '参数不是有效的 JSON。' }; }
    const handler = handlers[call.name];
    if (!handler || typeof args !== 'object' || Array.isArray(args)) return { ok: false, output: `未知工具：${call.name}` };
    try { return { ok: true, output: String(await handler(job, args, { signal, onProgress })).slice(0, 120_000) }; }
    catch (error) { return { ok: false, output: error.message }; }
  }

  return { definitions: DEFINITIONS, needsApproval: name => NEEDS_APPROVAL.has(name), describe, run,
    parse: call => { try { return JSON.parse(call.arguments || '{}'); } catch { return {}; } } };
}

module.exports = { createAgentTools };
