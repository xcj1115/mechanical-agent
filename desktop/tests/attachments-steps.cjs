'use strict';
// Steps for attachments.cjs, kept separate so each file stays short.
const content = body => body.messages.at(-1).content;
const textOf = value => typeof value === 'string' ? value : value.filter(part => part.type === 'text').map(part => part.text).join('');

async function steps({ app, w, at, click, invoke, text, chips, url, files, calls, assert, fs, path, PNG }) {
  await invoke('providers-save', { kind: 'custom', base_url: url, models: ['vision-model'], model_meta: { 'vision-model': { vision: true } } });
  await w.reload();
  await at('#version').waitFor({ state: 'attached' });
  await click('#new-chat');
  await click('#inference-chip');
  await click('#inference-model-link');
  await at('#inference-model-list').getByRole('button', { name: 'vision-model', exact: true }).click();
  await w.keyboard.press('Escape');

  // Drag a text file and a screenshot into the composer.
  await w.evaluate(async png => {
    const transfer = new DataTransfer();
    transfer.items.add(new File(['孔中心距 50 mm，公差 ±0.1'], '尺寸要求.txt', { type: 'text/plain' }));
    transfer.items.add(new File([Uint8Array.from(atob(png), c => c.charCodeAt(0))], '截图.png', { type: 'image/png' }));
    const target = document.querySelector('#composer');
    for (const type of ['dragenter', 'dragover', 'drop']) target.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: transfer }));
  }, PNG);
  await chips(2);
  await w.waitForFunction(() => document.querySelector('#chat-files .attachment-thumb')?.src.startsWith('data:image/png'));

  // The file button: a PDF with a text layer, a DXF and a folder that is refused.
  await app.evaluate(({ dialog }, list) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: list }); }, [files.pdf, files.dxf, files.folder]);
  await click('#chat-attach');
  await chips(4);
  await text('#toast', '是文件夹');
  await text('#chat-files', 'PDF · 共 1 页');
  await text('#chat-files', 'CAD 摘要');

  // Remove one chip before sending.
  await at('#chat-files').getByRole('button', { name: '移除 尺寸要求.txt' }).click();
  await chips(3);

  // Send with no text: the attachments alone make the message.
  await click('#run-task');
  await text('#chat-messages .chat-assistant', '已阅读附件');
  const sent = content(calls.at(-1));
  assert.ok(Array.isArray(sent) && sent.some(part => part.type === 'image_url'), 'image goes to the vision model');
  assert.ok(textOf(sent).startsWith('请查看附件。'));
  assert.ok(textOf(sent).includes('Plate thickness 10 mm'), 'PDF text is sent');
  assert.ok(textOf(sent).includes('CAD 读取摘要'), 'CAD summary is sent');
  assert.ok(!textOf(sent).includes('孔中心距'), 'removed chip is not sent');
  await text('#recent-list', '截图.png');

  // The conversation file panel lists the three files in the conversation folder.
  await click('#chat-files-toggle');
  await w.waitForFunction(() => document.querySelectorAll('#chat-file-list .chat-file-row').length === 3);
  const job = (await invoke('bootstrap')).history[0];
  const saved = job.messages[0].attachments;
  assert.ok(saved.every(item => item.path.includes(`conversations${path.sep}${job.id}`)), 'files are copied into the conversation folder');

  // Image preview opens in a dialog; PDF opens in the right panel.
  await at('.chat-user .chat-attachment').filter({ hasText: '截图.png' }).click();
  await w.waitForFunction(() => document.querySelector('#image-preview-img')?.src.startsWith('data:image/png'));
  await click('#image-preview-close');
  await at('#chat-file-list .chat-file-main').filter({ hasText: '设计说明.pdf' }).click();
  await text('#pdf-count', '1');
  await click('#chat-files-toggle');

  // Rename, then delete: the copy goes away, the original stays and the model is told.
  await at('#chat-file-list .chat-file-row').filter({ hasText: '设计说明.pdf' }).locator('[data-file-action="compose"]').click();
  await at('#file-rename-input').fill('板件说明.pdf');
  await at('#file-rename-input').press('Enter');
  await text('#chat-file-list', '板件说明.pdf');
  await text('.chat-user .chat-attachment', '板件说明.pdf');
  await at('#chat-file-list .chat-file-row').filter({ hasText: '板件说明.pdf' }).locator('[data-file-action="trash"]').click();
  await text('#file-delete-text', '原始文件');
  await click('#file-delete-confirm');
  await w.waitForFunction(() => document.querySelectorAll('#chat-file-list .chat-file-row').length === 2);
  await w.waitForFunction(() => document.querySelector('.chat-user .chat-attachment[data-deleted]'));
  await fs.access(files.pdf);
  const after = (await invoke('bootstrap')).history[0].messages[0].attachments.find(item => item.name === '板件说明.pdf');
  assert.equal(after.deleted, true);
  await assert.rejects(fs.access(after.path));
  await at('#chat-notes').fill('还记得那份说明吗？');
  await at('#chat-notes').press('Control+Enter');
  await w.waitForFunction(() => document.querySelectorAll('#chat-messages .chat-assistant:not(.chat-live)').length === 2);
  const history = calls.at(-1).messages.find(message => message.role === 'user' && textOf(message.content).includes('请查看附件'));
  assert.ok(textOf(history.content).includes('附件已被用户删除：板件说明.pdf'));
  assert.ok(!textOf(history.content).includes('Plate thickness'));

  // Deleting the conversation removes its folder.
  const folder = path.dirname(saved[0].path);
  await invoke('job-delete', [job.id]);
  await assert.rejects(fs.access(folder));
  await fs.access(files.dxf);
}

module.exports = { steps };
