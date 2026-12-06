'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
const fixtures = [process.env.MECH_AGENT_TEST_PART, process.env.MECH_AGENT_TEST_ASSEMBLY].filter(Boolean);
const dwg = process.env.MECH_AGENT_TEST_DWG;
const existingSample = process.env.MECH_AGENT_TEST_SAMPLE;
const templateA3 = process.env.MECH_AGENT_TEST_TEMPLATE_A3;
const templateA4 = process.env.MECH_AGENT_TEST_TEMPLATE_A4;
const pdfFixture = process.env.MECH_AGENT_TEST_PDF;
const pdfPlate = process.env.MECH_AGENT_TEST_PDF_PLATE;
const photoFixture = process.env.MECH_AGENT_TEST_PHOTO;
const incompletePhoto = process.env.MECH_AGENT_TEST_PHOTO_INCOMPLETE;
const pdfOutput = process.env.MECH_AGENT_TEST_PDF_OUTPUT;
const reviewedDrawingOutput = process.env.MECH_AGENT_TEST_REVIEW_DRAWING_OUTPUT;
const holeRepairPart = process.env.MECH_AGENT_TEST_HOLE_REPAIR_PART;
const testKey = 'desktop-smoke-key';
const mockModels = {
  interpret: { summary: '已读取板件轮廓和孔位。', findings: [], questions: [] },
  plan: { summary: '建议按轮廓建立底座，再加工经核对的孔。', steps: [], questions: [] },
  review: { summary: '已对照输入证据复核候选方案。', issues: [], questions: [] }
};

function mockApi(calls, prompts) {
  return http.createServer(async (req, res) => {
    try {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      assert.equal(req.method, 'POST');
      const body = JSON.parse(Buffer.concat(chunks));
      assert.equal(req.url, `/${body.model}/v1/chat/completions`);
      assert.equal(req.headers.authorization, `Bearer ${testKey}-${body.model}`);
      const probe = body.messages.length === 1;
      const content = probe ? null : body.messages[1].content;
      const prompt = probe ? null : JSON.parse(Array.isArray(content) ? content[0].text : content);
      const seen = Object.keys(prompt?.previous_stages || {});
      const verify = prompt && Object.hasOwn(prompt, 'candidate');
      calls.push({ model: body.model, probe, seen, verify });
      if (prompt) prompts.push(prompt);
      if (!probe) assert.ok(Object.hasOwn(mockModels, body.model));
      const system = probe ? '' : body.messages[0].content;
      const drawing = system.includes('任务是依据已有机械模型规划');
      const role = Object.keys(mockModels).find(key => system.includes(`"${Object.keys(mockModels[key])[1]}"`));
      const checks = verify ? JSON.parse(system.match(/检查顺序：(\[.*?\])。/)[1]) : [];
      const rules = drawing ? ['identity', 'views', 'dimensions', 'assembly', 'drafting', 'reconstruction', 'manufacturing']
        : ['identity', 'definition', 'feature_tree', 'constraints', 'roundtrip', 'assembly'];
      let reply = probe ? 'OK' : JSON.stringify(verify ? { return_to: null, checks: checks.map(() => ({
        status: 'pass', detail: '核验模拟通过', evidence_ids: [] })) } : seen.length === 5 ? {
        ...mockModels.review, acceptance: Object.fromEntries(rules
          .map(id => [id, { status: 'requires_cad_check', detail: '待实际 CAD 回读', evidence_ids: [] }]))
      } : mockModels[role]);
      if (system.includes('只凭随附的工程图页读出')) {
        assert.deepEqual(Object.keys(prompt), ['printed_text']);
        assert.equal(typeof prompt.printed_text, 'string');
        assert.ok(content[1].image_url.url.startsWith('data:image/jpeg;base64,'));
        reply = JSON.stringify({
          features: [{ view: 'A–A', feature: '法兰外圆', definition: '直径 100 mm' }],
          gaps: []
        });
      }
      if (prompt?.drawing_readback && system.includes('刚生成的单零件 CAD 候选图')) {
        const actual = prompt.drawing_readback;
        assert.ok(content[1].image_url.url.startsWith('data:image/jpeg;base64,'));
        assert.equal(actual.native_reopen, 'PASS');
        assert.equal(actual.dwg_readback, 'PASS');
        assert.ok(prompt.verified_plan.annotation);
        assert.equal(actual.independent_reading.features[0].definition, '直径 100 mm');
        assert.deepEqual(actual.independent_reading.gaps, []);
        const checks = Object.fromEntries(['size_layout','annotations','text','exchange','reconstruction'].map(key => [
          key, { status: 'pass', detail: '测试网关核验通过' }]));
        let verdict = 'pass';
        let sheet = null;
        let hole_group_id = null;
        const holeRepair = prompt.user_notes.includes('补齐矩形孔组');
        if (holeRepair) {
          assert.equal(actual.dimension_count, 4);
          checks.annotations = { status: 'fail', detail: '横向孔及内部结构仍缺尺寸和剖视。' };
          if (!prompt.earlier_attempts.length) {
            const [option] = actual.hole_position_repair_options;
            assert.equal(option.view, '俯视图');
            assert.equal(option.diameter_mm, 8);
            hole_group_id = option.id;
            verdict = 'rework';
          } else {
            assert.equal(actual.hole_position_repair, prompt.earlier_attempts[0].decision.hole_group_id);
            assert.deepEqual(actual.hole_coordinates_mm, [
              ['孔位','X','Y'], ['A','10','40'], ['B','90','40'], ['C','10','10'], ['D','90','10']
            ]);
            verdict = 'blocked';
          }
        } else if (prompt.user_notes.includes('漏标反例')) {
          verdict = 'blocked';
          checks.annotations = { status: 'fail', detail: '标注反例。孔位需补充，退回标注环节。' };
        } else if (!prompt.earlier_attempts.length) {
          assert.equal(actual.paper, 'A4');
          verdict = 'rework';
          sheet = { paper: 'A3', scale: '1:1' };
          checks.size_layout = { status: 'fail', detail: '模拟请求改用横向试排，检查更大的标注区。' };
        } else {
          assert.equal(actual.paper, 'A3');
        }
        if (!holeRepair) {
          assert.equal(actual.dimension_count, 7);
          assert.deepEqual(prompt.verified_plan.measured_cylinders.filter(row => row.type === 'external_cylinder_segment')
            .map(row => row.diameter_mm).sort((a,b) => a-b), [50, 100]);
        }
        reply = JSON.stringify({ verdict, checks, sheet, hole_group_id });
      }
      if (prompt?.source?.format === 'PDF') {
        const page = prompt.source.page;
        assert.ok(content[1].image_url.url.startsWith('data:image/jpeg;base64,'));
        assert.equal(prompt.source.evidence[0].id, `pdf-page-${page}`);
        let result = JSON.parse(reply);
        if (verify && (page === 57 || (page === 21 && seen.length === 2))) {
          result.checks[0] = { status: 'missing_evidence',
            detail: page === 57 ? '该页只有印章，未找到零件视图。' : '只见两处孔口，缺少孔深或贯穿依据。',
            evidence_ids: [`pdf-page-${page}`] };
        } else if (!verify && /阶段开始「(草图与建模方案|重建与交付复核)」/.test(system)) {
          const conflictingRead = page === 4 && seen.length === 5 && prompts.filter(item =>
            item.source?.page === 4 && !item.candidate && Object.keys(item.previous_stages).length === 5).length === 1;
          result.pdf_geometry = page === 1 ? { kind: 'rectangular_plate', dimensions: [
            { role: 'width', mm: 80, view: '主视图', box: [.44,.09,.49,.13] },
            { role: 'height', mm: 50, view: '主视图', box: [.07,.38,.12,.43] },
            { role: 'thickness', mm: 10, view: '侧视图', box: [.83,.75,.89,.80] },
          ], holes: [{
            diameter: { mm: 10, view: '主视图', box: [.40,.27,.46,.32] },
            x: { mm: 20, view: '主视图', box: [.23,.47,.28,.51] },
            y: { mm: 25, view: '主视图', box: [.21,.40,.26,.45] },
            through: { view: '主视图', box: [.45,.27,.55,.32] },
          }] } : { kind: 'orthogonal_cylinder_intersection', dimensions: [
            { role: 'diameter_a', mm: 30, view: '左上圆视图', box: conflictingRead ? [.55,.10,.65,.17] : [.22,.16,.29,.20] },
            { role: 'diameter_b', mm: 30, view: '左下圆视图', box: [.22,.50,.29,.55] },
            { role: 'span', mm: 30, view: '右上方形视图', box: [.44,.20,.47,.24] }
          ] };
        }
        reply = JSON.stringify(result);
      }
      if (prompt?.source?.format === 'PHOTO') {
        assert.ok(content[1].image_url.url.startsWith('data:image/jpeg;base64,'));
        assert.equal(prompt.source.evidence[0].id, 'drawing-photo');
        assert.equal(prompt.source.page, undefined);
        const result = JSON.parse(reply);
        if (verify && !seen.length && prompt.user_notes === '缺尺寸反例') {
          result.checks[0] = { status: 'missing_evidence', detail: '照片缺少厚度标注。', evidence_ids: ['drawing-photo'] };
        } else if (!verify && /阶段开始「(草图与建模方案|重建与交付复核)」/.test(system)) {
          result.drawing_geometry = { kind: 'rectangular_plate', holes: [], dimensions: [
            { role: 'width', mm: 80, view: '主视图', box: [.39,.08,.46,.17] },
            { role: 'height', mm: 50, view: '主视图', box: [.12,.30,.19,.39] },
            { role: 'thickness', mm: 10, view: '侧视图', box: [.84,.65,.91,.73] },
          ] };
        }
        reply = JSON.stringify(result);
      }
      if (!verify && system.includes('在正常 JSON 中返回 part_families 数组')) {
        const result = JSON.parse(reply);
        const family = prompt.source.format === 'PDF' && prompt.source.page === 4 ? 'intersection'
          : prompt.source.format === 'PHOTO' || prompt.source.page === 1 ? 'plate' : null;
        result.part_families = family ? [{ id: family, basis: '由图纸的多视图交叉核对',
          evidence_ids: [prompt.source.evidence[0].id] }] : [];
        reply = JSON.stringify(result);
      }
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({ choices: [{ message: { content: reply } }] }));
    } catch (error) { res.writeHead(400); res.end(); console.error(error.message); }
  });
}

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-desktop-test-'));
  const destination = process.env.MECH_AGENT_TEST_OUTPUT || path.join(root, 'test');
  await fs.mkdir(destination, { recursive: true });
  const captures = process.env.MECH_AGENT_TEST_SCREENSHOTS || destination;
  await fs.mkdir(captures, { recursive: true });
  const sample = existingSample ? path.join(root, path.basename(existingSample)) : path.join(destination, '四孔板-示例.dxf');
  await fs.copyFile(existingSample || path.join(__dirname, "../../tests/fixtures/plate.dxf"), sample);
  const output = path.join(destination, '实际任务');
  const env = { ...process.env, MECH_AGENT_DATA_DIR: path.join(root, 'data'),
    MECH_AGENT_PROFILE_DIR: path.join(root, 'profiles') };
  const calls = [], prompts = [];
  const mock = mockApi(calls, prompts);
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), executablePath,
    args: executablePath ? [] : ['.'], env, timeout: 30_000 });
  try {
    const w = await app.firstWindow();
    const scriptErrors = [];
    w.on('pageerror', error => scriptErrors.push(error.message));
    w.on('console', event => { if (event.type() === 'error' || event.type() === 'warning') console.error(event.text()); });
    const click = selector => w.locator(selector).click();
    const invoke = (name, arg) => w.evaluate(({ name, arg }) => window.desktop.invoke(name, arg), { name, arg });
    const screenshot = name => w.screenshot({ path: path.join(captures, `${name}.png`), animations: 'disabled' });
    const text = async (selector, expected) => {
      try {
        await w.waitForFunction(([s, value]) => document.querySelector(s)?.textContent.includes(value),
          [selector, expected], { polling: 100, timeout: 15_000 });
      } catch (error) {
        const actual = await w.locator(selector).textContent({ timeout: 1000 }).catch(() => null);
        throw new Error(`${selector}: expected ${JSON.stringify(expected)}; saw ${JSON.stringify(actual)}; page errors: ${scriptErrors.join(' / ')}`, { cause: error });
      }
    };
    const filesForDialog = filePaths => app.evaluate(({ dialog }, filePaths) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths });
    }, filePaths);
    const size = (width, height) => app.evaluate(({ BrowserWindow }, [width, height]) => {
      const win = BrowserWindow.getAllWindows()[0];
      win.setSize(width, height);
    }, [width, height]);
    const choose = async (picker, type, value) => {
      await click(`#${picker}-picker summary`);
      await click(`[data-${type}="${value}"]`);
    };
    const setTheme = async value => {
      await app.evaluate(({ nativeTheme }, value) => { nativeTheme.themeSource = value; }, value);
      await w.emulateMedia({ colorScheme: value });
    };
    await setTheme('light');
    await size(1420, 830);
    await w.waitForFunction(() => innerWidth > 1160);
    await w.locator('#work-title').waitFor();
    await text('#version', require('../package.json').version);
    assert.equal(await w.title(), 'Mechanical Agent');
    assert.match(await w.locator('#output-name').getAttribute('title'), /[\\/]Mechanical Agent[\\/]任务$/);
    assert.equal(await w.locator('#rail').isVisible(), false);
    await screenshot('01-工作台');
    await size(1129, 768);
    await w.waitForFunction(() => Math.abs(innerWidth - 1129) < 12);
    await click('#rail-toggle');
    await w.locator('#file-search').waitFor();
    const divider = w.getByRole('separator', { name: '右侧预览宽度' });
    const mainPane = w.locator('#content');
    const initial = await divider.boundingBox();
    assert.ok(initial, 'Right panel should be docked at the reference window width');
    const originalRail = (await w.locator('#rail').boundingBox()).width;
    const originalSidebar = (await w.locator('#sidebar').boundingBox()).width;
    await w.mouse.move(initial.x + initial.width / 2, initial.y + initial.height / 2);
    await w.mouse.down();
    await w.mouse.move(initial.x + initial.width / 2 - 120, initial.y + initial.height / 2, { steps: 12 });
    await w.mouse.up();
    assert.ok((await w.locator('#rail').boundingBox()).width >= originalRail + 100);
    assert.equal((await w.locator('#sidebar').boundingBox()).width, originalSidebar);
    assert.equal(await mainPane.evaluate(node => node.inert), false);
    await divider.press('ArrowRight');
    assert.ok((await w.locator('#rail').boundingBox()).width < originalRail + 120);
    await divider.press('Enter');
    assert.equal((await w.locator('#rail').boundingBox()).width, originalRail);
    await size(760, 720);
    await w.locator('#panel-scrim').waitFor();
    assert.equal(await mainPane.evaluate(node => node.inert), true);
    await w.keyboard.press('Escape');
    await w.locator('#rail').waitFor({ state: 'hidden' });
    assert.equal(await mainPane.evaluate(node => node.inert), false);
    await size(1420, 830);
    await w.waitForFunction(() => innerWidth > 1160);
    await text('#cad-list', 'SolidWorks');
    const status = await invoke('cad-status');
    if (!existingSample) assert.equal(status.SolidWorks.state, 'connected');
    if (!existingSample && (fixtures.length || dwg)) assert.equal(status.AutoCAD.state, 'connected');
    console.log('CAD:', JSON.stringify(status));

    if (!existingSample) {
      await choose('module', 'module', 'cad_to_sw');
      await choose('mode', 'mode', 'local');
      await filesForDialog([sample]);
      await click('#drop');
      await text('#source-list', path.basename(sample));
    }
    await filesForDialog([output]);
    await click('#pick-output');
    await text('#output-name', path.basename(output));
    assert.equal(await w.locator('#output-name').getAttribute('title'), output);
    await w.evaluate(() => { window.__completions = []; window.desktop.on('finished', data => window.__completions.push(data.job)); });
    let completed = 0;
    const run = async (expectComplete = true) => {
      await click('#run-task');
      const handle = await w.waitForFunction(index => {
        const error = document.getElementById('task-error');
        return window.__completions[index] || (!error.hidden && error.textContent ? { submitError: error.textContent } : false);
      }, completed++, { timeout: 360_000, polling: 100 });
      const job = await handle.jsonValue();
      assert.ok(!job.submitError, job.submitError);
      if (expectComplete) assert.equal(job.status, 'complete', JSON.stringify({ error: job.error, results: job.results, log: job.log }));
      return job;
    };
    const verifyModel = async () => {
      const model = await run();
      const row = model.results[0];
      assert.equal(row.state, 'cad_complete');
      assert.ok(row.files.some(file => file.toLowerCase().endsWith('.sldprt')));
      const report = JSON.parse(await fs.readFile(path.join(row.folder, '执行报告.json'), 'utf8'));
      assert.deepEqual(report.verification.envelope_mm.map(n => Math.round(n * 1000) / 1000), [80, 50, 10]);
      assert.equal(report.verification.verified_cylinders_mm.length, 4);
      assert.equal(report.verification.reopened?.body_count, 1);
      assert.equal(report.verification.reopened.verified_cylinders_mm.length, 4);
      assert.equal(report.verification.constraint_status, 'all_sketches_fully_defined');
      assert.equal(report.verification.solid_feature_count, 2);
      assert.deepEqual(report.verification.ordered_operations.map(step => step.feature), ['拉伸基体', '贯穿切除']);
      assert.equal(report.verification.reopened.sketches.length, 2);
      for (const sketch of report.verification.reopened.sketches) {
        assert.equal(sketch.solidworks_status, 3);
        assert.ok(sketch.driving_dimensions.length > 0 && sketch.geometry_matches_plan);
      }
      assert.ok(model.log.some(step => step.label === '确定建模基准'));
      assert.ok(model.log.some(step => step.label === '草图完全定义'));
      console.log('建模:', row.source, row.folder);
    };
    if (!existingSample) await verifyModel();
    if (!existingSample && dwg) {
      await click('#new-task');
      await choose('module', 'module', 'cad_to_sw');
      await choose('mode', 'mode', 'local');
      await filesForDialog([output]);
      await click('#pick-output');
      await filesForDialog([dwg]);
      await click('#drop');
      await text('#source-list', path.basename(dwg));
      await verifyModel();
    }

    if (templateA3 && templateA4) {
      await click('#settings-open');
      await click('[data-settings-nav="templates"]');
      await w.locator('#templates-title').waitFor();
      await filesForDialog([templateA3]);
      await click('[data-template-import="a3"]');
      await text('#template-a3-name', path.basename(templateA3));
      await filesForDialog([templateA4]);
      await click('[data-template-import="a4"]');
      await text('#template-a4-name', path.basename(templateA4));
      await filesForDialog([templateA3]);
      await click('[data-template-import="a4"]');
      await text('#template-note', '无法识别 A4 纵向');
      assert.equal(await w.locator('#template-a4-name').textContent(), path.basename(templateA4));
      await click('[data-template-clear="a4"]');
      await text('#template-a4-name', '使用内置图框');
      await filesForDialog([templateA4]);
      await click('[data-template-import="a4"]');
      await text('#template-a4-name', path.basename(templateA4));
      await screenshot('00-出图模板设置');
      await Promise.all([w.waitForEvent('domcontentloaded'),
        app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.reload())]);
      await click('#settings-open');
      await click('[data-settings-nav="templates"]');
      await text('#template-a3-name', path.basename(templateA3));
      await text('#template-a4-name', path.basename(templateA4));
      await w.evaluate(() => { window.__completions = []; window.desktop.on('finished', data => window.__completions.push(data.job)); });
      completed = 0;
      console.log('两个模板导入、错向校验、恢复内置、重新打开设置通过。');
      await click('#settings-back');
    }

    if (!existingSample && fixtures.length) {
      await click('#new-task');
      await choose('module', 'module', 'sw_to_cad');
      await filesForDialog([output]);
      await click('#pick-output');
      await filesForDialog(fixtures);
      await click('#drop');
      await text('#source-list', path.basename(fixtures.at(-1)));
      const draftingNote = '给机械臂生成零件图与装配图，保留 PDF 供审阅。';
      await w.locator('#notes').fill(draftingNote);
      const drawings = await run();
      assert.equal(drawings.notes, draftingNote);
      await text('#thread-request', draftingNote);
      for (const [i, row] of drawings.results.entries()) {
        assert.equal(row.dwg, 'PASS');
        assert.equal(row.state, 'drawing_review_only');
        assert.equal(row.acceptance.verdict, 'review_only');
        for (const ext of ['.dwg', '.dxf', '.pdf', '.slddrw']) {
          assert.ok(row.files.some(file => file.toLowerCase().endsWith(ext)));
        }
        if (templateA3 && templateA4) {
          const report = JSON.parse(await fs.readFile(path.join(row.folder, '执行报告.json'), 'utf8')).verification;
          const frame = report.paper_mm[0] === 420 ? templateA3 : templateA4;
          assert.equal(report.cad_template.name, path.basename(frame));
          assert.equal(report.frame_selection.source, 'preset');
          assert.deepEqual(report.cad_template.applied_to, ['DWG', 'DXF', 'PDF']);
          assert.deepEqual(report.dwg.layers['7标注层'], [25, 'Continuous']);
          assert.deepEqual(report.dwg.layers['3中心线层'], [25, 'CENTER2']);
          assert.deepEqual(report.dwg.layers['4虚线层'], [25, 'DASHED2']);
          assert.equal(report.pdf.plot_scale, '1:1');
          const choice = report.drawing_plan.sheet_candidates.find(candidate => candidate.paper === report.drawing_plan.selected_paper);
          assert.ok(choice.fits && choice.annotated_box_percent > 0 && choice.annotated_box_percent <= 100);
          assert.equal(choice.main_scale, report.scale);
          assert.equal(report.drawing_plan.final_annotated_footprint.annotated_box_percent, choice.annotated_box_percent);
          if (report.section) {
            assert.ok(report.section.labels.includes('A') && report.section.hatches > 0);
            assert.equal(report.reopen_native, 'PASS');
            assert.equal(report.dxf.entities.HATCH, report.section.hatches);
            assert.equal(report.pdf.section_lines_checked,
              Object.values(report.dxf.section_outlines).filter(([type]) => type === 'LINE').length);
            assert.deepEqual(report.dwg.layers['5剖面线层'], [25, 'Continuous']);
            const planned = [...report.section.dimensions, ...report.section.mounting_dimensions,
              ...(report.section.pitch_circle ? [report.section.pitch_circle] : [])];
            assert.deepEqual(report.dwg.verified_cad_dimensions.map(dim => dim.value_mm), planned.map(dim => dim.mm));
            assert.ok(report.dwg.verified_cad_dimensions.every(dim => dim.handle && dim.bounds_mm.length === 4));
          }
          assert.ok(drawings.log.some(step => step.source === row.source && step.label === '选定图框与比例'));
          if (/\.sldprt$/i.test(row.source)) {
            assert.deepEqual(report.drawing_plan.sheet_candidates.map(candidate => candidate.paper).sort(), ['A3', 'A4']);
          }
          if (/\.sldasm$/i.test(row.source)) assert.ok(report.dwg.assembly_annotations.bom_rows > 0);
        }
        console.log('出图:', row.source, row.coverage, row.folder);
        const pdf = path.basename(row.files.find(file => file.toLowerCase().endsWith('.pdf')));
        await w.locator('#thread-results').getByRole('button', { name: `预览 ${pdf}`, exact: true }).nth(
          drawings.results.slice(0, i).filter(result => result.files.some(file => path.basename(file) === pdf)).length).click();
        await text('#pdf-title', pdf);
        await w.locator('#pdf-canvas').waitFor({ timeout: 20_000 });
        await text('#pdf-count', '1 / 1');
        assert.ok(await w.locator('#pdf-canvas').evaluate(canvas =>
          canvas.getBoundingClientRect().bottom <= document.querySelector('#pdf-body').getBoundingClientRect().bottom + 1));
        const ink = await w.locator('#pdf-canvas').evaluate(canvas => {
          const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
          let marked = 0;
          for (let i = 0; i < pixels.length; i += 4) if (pixels[i] + pixels[i + 1] + pixels[i + 2] < 470) marked++;
          return marked / (canvas.width * canvas.height);
        });
        assert.ok(ink > .001 && ink < .4, `unexpected plot coverage: ${ink}`);
        if (i === drawings.results.length - 1) await screenshot('03-会话与图纸预览');
      }
      assert.equal(await w.getByRole('tablist').getByRole('tab').count(), 1 + drawings.results.length);
      await click('#rail-tab-files');
      const search = w.locator('#file-search');
      const assembly = drawings.results.find(result => /\.sldasm$/i.test(result.source));
      const assemblyPdf = assembly ? path.basename(assembly.files.find(file => /\.pdf$/i.test(file))) : '';
      const query = assemblyPdf || '装配图';
      await search.fill(query);
      await text('#browser-heading', '搜索结果');
      if (assemblyPdf) await text('#browser-files', assemblyPdf);
      await click('#tab-add');
      assert.equal(await search.inputValue(), '');
      await click('#rail-tab-files');
      assert.equal(await search.inputValue(), query);
      await search.clear();
      await click('#browse-details');
      await text('#current-state', '已完成');
      await text('#timeline', '处理');
      await click('#rail-tab-files');
      await screenshot('02-会话与产物');
      await click('#summary-toggle');
      await text('#summary-output-label', `· ${drawings.results.reduce((count, row) => count + row.files.length, 0)}`);
      await text('#summary-source-list', path.basename(fixtures[0]));
      await click('#summary-outputs summary');
      await w.locator('#summary-output-list [data-ext="pdf"]').first().waitFor();
      await screenshot('04-任务摘要');
      await app.evaluate(({ shell }) => {
        globalThis.__openedFromSummary = new Promise(resolve => { shell.openPath = async file => { resolve(file); return ''; }; });
      });
      await w.locator('#summary-source-list button').first().click();
      assert.equal(path.basename(await app.evaluate(() => globalThis.__openedFromSummary)), path.basename(fixtures[0]));
      await click('#summary-all');
      assert.equal(await w.locator('#browser-source-list button').count(), fixtures.length);
      await w.locator('#browser-files button[data-ext="json"]').filter({ hasText: '执行报告.json' }).first().click();
      await w.locator('#text-data').waitFor();
      assert.ok(JSON.parse(await w.locator('#text-data').textContent()).verification);
      await w.getByRole('tab', { name: /\.pdf$/i }).last().click();
      await w.locator('#pdf-canvas').waitFor();
      const previewWidth = (await w.locator('#pdf-canvas').boundingBox()).width;
      await click('#rail-expand');
      await w.waitForFunction(width => {
        const canvas = document.querySelector('#pdf-canvas');
        const body = document.querySelector('#pdf-body');
        const heightLimited = body.dataset.fit === 'true'
          && canvas.getBoundingClientRect().height >= body.clientHeight - 28;
        return canvas.getBoundingClientRect().width > width + 80 || heightLimited;
      }, previewWidth);
      await w.keyboard.press('Escape');
      assert.equal(await w.locator('#rail-expand').getAttribute('aria-pressed'), 'false');
      await click('#rail-tab-files');

      if (await w.locator('#sidebar-toggle').getAttribute('aria-expanded') === 'false') await click('#sidebar-toggle');
      // The overlay threshold depends on renderer width, not the native frame width or Windows DPI.
      await app.evaluate(({ BrowserWindow }) => {
        const win = BrowserWindow.getAllWindows()[0];
        win.setMinimumSize(670, 610);
        win.setContentSize(735, 720);
      });
      await w.waitForFunction(() => innerWidth <= 760);
      if (!(await w.locator('#rail').isVisible())) await click('#rail-toggle');
      await w.locator('#panel-scrim').waitFor();
      assert.equal(await w.locator('#content').evaluate(node => node.inert), true);
      await w.keyboard.press('Escape');
      await w.locator('#rail').waitFor({ state: 'hidden' });
      assert.equal(await w.locator('#content').evaluate(node => node.inert), false);
      await w.locator('#notes').waitFor();
      await size(1420, 830);
      await w.waitForFunction(() => innerWidth > 1160);
      await click('#rail-toggle');
      await setTheme('dark');
      await w.waitForFunction(() => matchMedia('(prefers-color-scheme: dark)').matches);
      await screenshot('05-深色模式');
      await setTheme('light');
      await w.waitForFunction(() => !matchMedia('(prefers-color-scheme: dark)').matches);
    }
    assert.equal(calls.length, 0, 'Local CAD jobs contacted a model');

    await click('#settings-open');
    await w.locator('#settings-page').waitFor();
    await click('[data-settings-nav="providers"]');
    const url = `http://127.0.0.1:${mock.address().port}`;
    for (const [role, label] of Object.entries({ interpret: '读图模型', plan: '方案模型', review: '复核模型' })) {
      await click('#new-profile');
      for (const [field, value] of Object.entries({ name: label, url: `${url}/${role}/v1`, key: `${testKey}-${role}` }))
        await w.locator(`#profile-${field}`).fill(value);
      await w.locator('[data-model-id]').first().fill(role);
      if (pdfFixture || pdfPlate || photoFixture || reviewedDrawingOutput || holeRepairPart) {
        await w.locator('.model-detail-toggle').first().click();
        await w.getByLabel('图片输入').selectOption('yes');
      }
      await click('#save-profile');
      await text('#providers-note', '供应商已保存');
    }
    await w.getByRole('button', { name: '测试：复核模型', exact: true }).click();
    await text('#providers-note', '连接成功');
    await click('[data-settings-nav="routes"]');
    await text('#route-acceptance', '仅凭最终图');
    const profiles = await invoke('settings-read');
    const profileIds = new Map(profiles.profiles.map(profile => [profile.model, profile.id]));
    for (const phase of ['interpret', 'plan', 'layout', 'annotation', 'exchange', 'review'])
      await w.locator('#route-' + phase).selectOption(profileIds.get('review'));
    await click('#save-route');
    await text('#route-note', '已保存');
    await click('[data-route="cad_to_sw"]');
    await text('#route-acceptance', '每张实体驱动草图完全定义');
    const stages = Object.entries({
      intake_review: 'interpret', interpret: 'interpret', classify_views: 'interpret',
      plan: 'plan', feature_checks: 'plan', review: 'review'
    });
    for (const [stage, role] of stages)
      await w.locator('#route-' + stage).selectOption(profileIds.get(role));
    await click('#save-route');
    await text('#route-note', '已保存');
    await screenshot('06-模型与任务分工');
    const settings = await fs.readFile(path.join(env.MECH_AGENT_PROFILE_DIR, 'settings.json'), 'utf8');
    assert.doesNotMatch(settings, /desktop-smoke-key/);
    assert.ok(profiles.profiles.every(p => p.hasKey && !Object.hasOwn(p, 'secret')));

    await click('#settings-back');
    await click('#new-task');
    await choose('module', 'module', 'cad_to_sw');
    await choose('mode', 'mode', 'models');
    await filesForDialog([output]);
    await click('#pick-output');
    await text('#output-name', path.basename(output));
    await filesForDialog([sample]);
    await click('#drop');
    await text('#source-list', path.basename(sample));
    const originalNote = '优先识别厚度。参考 C:\\Private\\sample.txt';
    await w.locator('#notes').fill(originalNote);
    const planned = await run();
    assert.equal(planned.results[0].state, 'planning_complete');
    assert.equal(planned.results[0].acceptance.verdict, 'needs_cad_verification');
    await text('#thread-results', '最终验收 · 待 CAD 实测');
    assert.deepEqual(calls.slice(1), stages.flatMap(([, model], index) => [false, true].map(verify => ({
      model, probe: false, seen: stages.slice(0, index).map(([stage]) => stage), verify
    }))));
    assert.equal(calls[0].probe, true);
    await screenshot('07-多模型协作结果');
    const jobs = JSON.parse(await fs.readFile(path.join(env.MECH_AGENT_DATA_DIR, 'jobs.json'), 'utf8')).jobs;
    assert.equal(jobs.length, existingSample ? 1 : 2 + Number(Boolean(fixtures.length)) + Number(Boolean(dwg)));
    assert.ok(jobs.every(j => j.status === 'complete'));
    await Promise.all([w.waitForEvent('domcontentloaded'),
      app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.reload())]);
    await w.locator('#work-title').waitFor();
    await w.keyboard.press('Control+k');
    await w.locator('#history-search').fill(path.basename(sample));
    await w.locator('#history-list .history-entry').first().click();
    await text('#thread-status', '候选方案已保存');
    await click('#nav-back');
    await w.locator('#history-search').waitFor();
    await click('#nav-forward');
    await text('#thread-status', '候选方案已保存');
    await w.evaluate(() => { window.__completions = []; window.desktop.on('finished', data => window.__completions.push(data.job)); });
    completed = 0;
    // Reopening a saved task restores its input and keeps follow-ups linked to the original run.
    await text('#source-list', path.basename(sample));
    await text('#task-models', '各环节使用任务分工');
    assert.equal(await w.locator('#output-name').getAttribute('title'), output);
    const followup = '继续，重点核对孔的位置';
    await w.locator('#notes').fill(followup);
    const refined = await run();
    assert.equal(refined.continuedFrom, planned.id);
    assert.deepEqual(refined.sources, planned.sources);
    assert.equal(refined.notes, followup);
    const requestsPerRun = stages.length * 2;
    assert.equal(prompts.length, requestsPerRun * 2);
    for (const prompt of prompts.slice(requestsPerRun)) {
      assert.equal(prompt.user_notes, followup);
      assert.match(prompt.prior_runs[0].notes, /^优先识别厚度/);
      assert.doesNotMatch(prompt.prior_runs[0].notes, /Private|sample\.txt/);
      assert.equal(prompt.prior_runs[0].summaries.length, stages.length);
    }
    await text('#thread-previous-label', '前文记录 · 1 次执行');
    await click('#thread-previous summary');
    await text('#thread-previous-list', originalNote);
    await choose('mode', 'mode', 'local');
    await w.locator('#notes').fill('继续');
    const local = await run(false);
    assert.equal(local.continuedFrom, refined.id);
    assert.deepEqual(local.sources, refined.sources);
    assert.equal(local.mode, 'local');
    assert.equal(local.notes, '继续');
    assert.ok(local.log.some(step => step.label === '开始处理'));
    assert.equal(prompts.length, requestsPerRun * 2);
    await text('#thread-previous-label', '前文记录 · 2 次执行');
    const alternate = path.join(destination, '另一个样例.dxf');
    await fs.copyFile(sample, alternate);
    await fs.rename(sample, path.join(destination, '已移动样例.dxf'));
    await click('#run-task');
    await text('#task-error', '已移动或不可用，请重新选择');
    await filesForDialog([alternate]);
    await click('#drop');
    await text('#source-list', path.basename(alternate));
    await choose('mode', 'mode', 'models');
    const separate = await run();
    assert.equal(separate.continuedFrom, undefined);
    assert.ok(prompts.slice(requestsPerRun * 2).every(prompt => !Object.hasOwn(prompt, 'prior_runs')));
    if (!existingSample && fixtures.length === 1 && /\.sldprt$/i.test(fixtures[0])) {
      await w.keyboard.press('Control+k');
      await w.locator('#history-search').fill(path.basename(fixtures[0]));
      await w.locator('#history-list .history-entry').first().click();
      await choose('mode', 'mode', 'models');
      const count = prompts.length;
      const audited = await run();
      assert.ok(audited.continuedFrom);
      assert.equal(prompts.length - count, requestsPerRun);
      const readback = prompts.slice(count).map(prompt => prompt.source.drawing_readback);
      assert.ok(readback.every(row => row?.native_reopen === 'PASS' && row?.dwg_readback === 'PASS' &&
        row.frame_selection.source === (templateA3 && templateA4 ? 'preset' : 'builtin') &&
        !row.sheet_text_sample.includes('审阅图')));
    }
    const pdfCases = [
      ...(pdfFixture ? [4, 21, 57].map(page => ({ file: pdfFixture, page, count: 100 })) : []),
      ...(pdfPlate ? [{ file: pdfPlate, page: 1, count: 1 }] : []),
    ];
    if (pdfCases.length) {
      for (const {file, page, count} of pdfCases) {
        await click('#new-task');
        await choose('module', 'module', 'cad_to_sw');
        await filesForDialog([file]);
        await click('#drop');
        await w.locator('#pdf-source-page').fill(String(page));
        await click('#pdf-source-preview');
        await text('#pdf-source-count', `第 ${page} 页 / 共 ${count} 页`);
        await w.locator('#pdf-source-image').waitFor();
        await filesForDialog([pdfOutput || output]);
        await click('#pick-output');
        const before = prompts.length;
        const result = await run(page === 4 || page === 1);
        const [row] = result.results;
        assert.equal(result.pdfPage, page);
        assert.equal(prompts.length - before, {1:12,4:16,21:6,57:2}[page]);
        assert.ok(prompts.slice(before).every(prompt => !prompt.prior_runs && prompt.source.page === page));
        const report = JSON.parse(await fs.readFile(path.join(row.folder, '任务结果.json'), 'utf8'));
        assert.ok(row.files.includes('图纸页预览.jpg'));
        if (page === 1) {
          assert.equal(report.state, 'cad_complete');
          assert.equal(report.coverage, 'complete_for_pdf_rectangular_plate');
          assert.equal(report.part_families[0].id, 'plate');
          assert.equal(report.verification.body_count, 1);
          assert.equal(report.verification.reopened.sketches.length, 2);
          assert.ok(Math.abs(report.verification.volume_mm3 - (40000 - 250 * Math.PI)) < .1);
        } else if (page === 4) {
          assert.equal(report.state, 'cad_complete');
          assert.equal(report.verification.body_count, 1);
          assert.equal(report.verification.reopened.sketches.length, 2);
          assert.ok(Math.abs(report.verification.volume_mm3 - 18000) < .1);
          const feedback = prompts.slice(before).find(item => !item.candidate && item.repair_feedback);
          assert.equal(feedback.repair_feedback[0].detected_in, 'review');
          assert.ok(report.stage_attempts.some(item => item.id === 'review' && item.verification.status === 'rework'));
          const part = row.files.find(file => /\.sldprt$/i.test(file));
          assert.ok(part && (await fs.stat(path.join(row.folder, part))).size > 0);
          await text('#thread-status', '可编辑的 SolidWorks 模型已生成并保存');
        } else {
          assert.equal(result.status, 'failed');
          assert.equal(report.state, 'blocked');
          assert.match(row.error, page === 21 ? /缺少孔深或贯穿/ : /只有印章/);
          assert.ok(row.files.every(file => !/\.sldprt$/i.test(file)));
        }
        console.log(`PDF 第 ${page} 页: ${report.state} ${row.folder}`);
      }
    }
    if (photoFixture) {
      for (const missing of [false, true]) {
        await click('#new-task');
        await choose('module', 'module', 'cad_to_sw');
        if (missing) {
          await filesForDialog([incompletePhoto || photoFixture]);
          await click('#drop');
        } else {
          await w.evaluate(({ bytes, name }) => {
            const transfer = new DataTransfer();
            transfer.items.add(new File([Uint8Array.from(atob(bytes), ch => ch.charCodeAt(0))], name, { type: 'image/jpeg' }));
            document.querySelector('#notes').dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: transfer }));
          }, { bytes: (await fs.readFile(photoFixture)).toString('base64'), name: path.basename(photoFixture) });
        }
        await text('#source-list', path.basename(missing && incompletePhoto || photoFixture));
        await text('#mode-label', '模型协作');
        assert.equal(await w.locator('#pdf-source-page').isVisible(), false);
        await click('#pdf-source-preview');
        await w.locator('#pdf-source-image').waitFor();
        await text('#pdf-source-count', '像素');
        await w.locator('#notes').fill(missing ? '缺尺寸反例' : '从照片建模');
        const before = prompts.length;
        const result = await run(!missing);
        const [row] = result.results;
        const report = JSON.parse(await fs.readFile(path.join(row.folder, '任务结果.json'), 'utf8'));
        assert.equal(prompts.length - before, missing ? 2 : 12);
        assert.ok(row.files.includes('图纸页预览.jpg'));
        if (missing) {
          assert.equal(result.status, 'failed');
          assert.match(row.error, /缺少厚度/);
          assert.ok(row.files.every(file => !/\.sldprt$/i.test(file)));
        } else {
          assert.equal(report.state, 'cad_complete');
          assert.deepEqual(report.verification.envelope_mm.map(n => Math.round(n * 1000) / 1000), [80, 50, 10]);
          assert.equal(report.verification.reopened.body_count, 1);
          assert.equal(report.verification.constraint_status, 'all_sketches_fully_defined');
          const part = row.files.find(file => /\.sldprt$/i.test(file));
          assert.ok(part && (await fs.stat(path.join(row.folder, part))).size > 0);
          await text('#thread-status', '可编辑的 SolidWorks 模型已生成并保存');
        }
        console.log(`图片建模: ${report.state} ${row.folder}`);
      }
    }
    if (reviewedDrawingOutput) {
      for (const blocked of [false, true]) {
        await click('#new-task');
        await choose('module', 'module', 'sw_to_cad');
        await choose('mode', 'mode', 'models');
        await filesForDialog([fixtures[0]]);
        await click('#drop');
        await filesForDialog([reviewedDrawingOutput]);
        await click('#pick-output');
        await w.locator('#review-drawing').check();
        await w.locator('#notes').fill(blocked ? '漏标反例' : '用同一比例，试横向视图以便对照');
        const result = await run(!blocked);
        const [row] = result.results;
        const report = JSON.parse(await fs.readFile(path.join(row.folder, '任务结果.json'), 'utf8'));
        assert.equal(result.reviewDrawing, true);
        for (const attempt of report.drawing_attempts) {
          assert.match(attempt.pdf_sha256, /^[0-9a-f]{64}$/);
          assert.equal(attempt.independent_reading.features[0].definition, '直径 100 mm');
          assert.equal(attempt.decision.checks.reconstruction.status, 'pass');
        }
        if (blocked) {
          assert.equal(report.state, 'blocked');
          assert.match(row.error, /标注反例/);
          assert.ok(row.files.every(file => !file.startsWith('CAD产物/')));
          await assert.rejects(fs.stat(path.join(row.folder, 'CAD产物')), { code: 'ENOENT' });
        } else {
          assert.deepEqual(report.drawing_attempts.map(attempt => [attempt.paper, attempt.decision.verdict]), [
            ['A4', 'rework'], ['A3', 'pass']
          ]);
          assert.equal(report.verification.drawing_plan.selected_paper, 'A3');
          assert.equal(report.acceptance.checks.find(check => check.id === 'reconstruction').status, 'partial');
          if (!templateA3) {
            assert.equal(report.verification.pdf.plot_scale, '1:1');
            assert.equal(report.verification.pdf.frame_path_bounds_mm.length, 4);
            assert.ok(report.verification.dxf.sheet_text_sample.includes('图号'));
            assert.ok(!report.verification.dxf.sheet_text_sample.some(text => text === '—' || /^图号.*—$/.test(text)));
          }
          assert.equal(Object.keys(report.verification.drawing_plan.final_annotated_footprint.blank_margins_mm).length, 4);
          assert.equal(row.files.filter(file => file.startsWith('CAD产物/')).length, 4);
          for (const attempt of report.drawing_attempts) {
            const entries = await fs.readdir(path.join(row.folder, attempt.candidate, '候选图'));
            assert.equal(entries.length, 4);
          }
          await text('#thread-status', '已保存出图审阅件');
        }
        console.log(`出图核验 ${report.state}: ${row.folder}`);
      }
    }
    if (holeRepairPart) {
      await click('#new-task');
      await choose('module', 'module', 'sw_to_cad');
      await choose('mode', 'mode', 'models');
      await filesForDialog([holeRepairPart]);
      await click('#drop');
      await filesForDialog([reviewedDrawingOutput || output]);
      await click('#pick-output');
      await w.locator('#review-drawing').check();
      await w.locator('#notes').fill('补齐矩形孔组；复核横向孔与内部结构。');
      const result = await run(false);
      const [row] = result.results;
      assert.equal(result.status, 'failed');
      const report = JSON.parse(await fs.readFile(path.join(row.folder, '任务结果.json'), 'utf8'));
      assert.deepEqual(report.drawing_attempts.map(attempt => attempt.decision.verdict), ['rework', 'blocked']);
      assert.match(row.error, /横向孔及内部结构/);
      const repaired = path.join(row.folder, report.drawing_attempts[1].candidate);
      const native = JSON.parse(await fs.readFile(path.join(repaired, '执行报告.json'), 'utf8'));
      assert.equal(native.verification.hole_position_repair, 'hole-group-11');
      assert.equal(native.verification.hole_coordinates_from_projection_envelope_mm.length, 5);
      assert.equal(native.verification.reopen_native, 'PASS');
      assert.equal(native.verification.dwg.status, 'PASS');
      await assert.rejects(fs.stat(path.join(row.folder, 'CAD产物')), { code: 'ENOENT' });
      console.log(`孔位返修后保留其他缺项: ${repaired}`);
    }
    await click('#new-task');
    assert.equal(await w.locator('#source-list .chip').count(), 0);
    assert.deepEqual(scriptErrors, []);
    console.log('六阶段模型接力与历史记录验证通过:', planned.results[0].folder);
  } finally {
    await app.close();
    mock.close();
  }
}

main().catch(error => { console.error(error); process.exit(1); });
