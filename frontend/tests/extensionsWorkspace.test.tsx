// @vitest-environment jsdom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import ExtensionsWorkspace from '../src/components/ExtensionsWorkspace';

let host: HTMLDivElement, root: Root, items: any[], calls: any[], onChanged: ReturnType<typeof vi.fn>;
let failure = false;
const request = async (path: string, method = 'GET', body?: any) => {
  calls.push({ path, method, body });
  if (path === '/extensions' && method === 'GET') return { items, personal_skills: [], evaluations: [], runtime: { ready: false, reason: '测试环境没有沙箱服务' } };
  if (failure) throw new Error('扩展已更新，请刷新后重试');
  if (method === 'POST' && path === '/extensions') {
    const item = { id: 'ext-test', version: 1, revision: 1, active_version: null, manifest: body.manifest, permissions: ['reference:read'], check: null };
    items = [item]; return { item };
  }
  if (path.endsWith('/check')) { items[0].check = { static_passed: true, quality_score: null, release_ready: false, blockers: ['尚未完成质量评测'] }; return { item: items[0] }; }
  if (path.endsWith('/evaluate')) return { job_id: 'unit-job', status: 'running', cases: 600 };
  if (method === 'DELETE') { items = []; return { removed: true }; }
  return {};
};
beforeEach(async () => {
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  items = []; calls = []; failure = false; onChanged = vi.fn().mockResolvedValue(undefined);
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
  await act(async () => root.render(<ExtensionsWorkspace request={request} busy={false} onSkillsChanged={onChanged} />));
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.restoreAllMocks(); });
const button = (text: string) => [...host.querySelectorAll('button')].find(b => b.textContent?.trim() === text)!;
const click = async (element: Element) => { expect(element).toBeTruthy(); await act(async () => element.dispatchEvent(new MouseEvent('click', { bubbles: true }))); };
const fill = async (selector: string, value: string) => {
  const element = host.querySelector<HTMLInputElement | HTMLTextAreaElement>(selector)!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(element.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, 'value')!.set!.call(element, value);
    element.dispatchEvent(new Event('input', { bubbles: true }));
  });
};
async function createSkill() {
  await click(button('添加')); await click(button('创建技能'));
  await fill('#personal-skill-title', '通勤方法'); await fill('#personal-skill-description', '按重量和预算比较'); await fill('#personal-skill-body', '先确认预算，不猜参数');
  await act(async () => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
}

it('仅展示插件、技能和连接器入口，新建表单按需出现', async () => {
  expect([...host.querySelectorAll('[role=tab]')].map(tab => tab.textContent)).toEqual(['插件0', '技能0', '连接器0']);
  await click(button('添加'));
  expect(button('创建智能体')).toBeUndefined();
  expect(host.querySelector('form')).toBeNull();
  expect(host.textContent).toContain('发现模板');
});
it('保存的是草稿，不能静态检查后直接启用，也不向旧技能接口写入', async () => {
  await createSkill(); await click(button('管理'));
  expect(button('同意权限并启用').disabled).toBe(true);
  expect(button('检查当前版本')).toBeUndefined();
  expect(button('导出扩展包')).toBeUndefined();
  await click(button('更多···'));
  await click(button('检查当前版本'));
  expect(host.textContent).toContain('尚未完成质量评测');
  expect(button('同意权限并启用').disabled).toBe(true);
  expect(calls.some(c => c.path.startsWith('/my-skills'))).toBe(false);
  expect(onChanged).toHaveBeenCalled();
});
it('搜索匹配说明与标签，切换分类不会把技能当插件展示', async () => {
  await createSkill(); await fill('[aria-label="搜索扩展"]', '重量'); expect(host.textContent).toContain('通勤方法');
  await fill('[aria-label="搜索扩展"]', '不存在'); expect(host.textContent).not.toContain('通勤方法');
  await fill('[aria-label="搜索扩展"]', ''); await click(host.querySelector('[role=tab]')!);
  expect(host.textContent).not.toContain('通勤方法');
});
it('失败保留正文，不显示已保存', async () => {
  failure = true; await createSkill();
  expect(host.querySelector<HTMLTextAreaElement>('#personal-skill-body')?.value).toBe('先确认预算，不猜参数');
  expect(host.querySelector('[role=alert]')?.textContent).toContain('已更新');
  expect(items).toHaveLength(0);
});
it('完整评测需显式启动，请求不包含客户端分数', async () => {
  await createSkill(); await click(button('管理')); await click(button('运行完整评测'));
  expect(calls.some(c => c.path.endsWith('/evaluate'))).toBe(false);
  expect(host.textContent).toContain('600 项安全专项'); expect(host.textContent).toContain('600 个选购场景'); await click(button('开始评测'));
  expect(calls.find(c => c.path.endsWith('/evaluate'))?.body).toEqual({ expected_revision: 1 });
});
it('模板只填入编辑器，不自动安装或启用', async () => {
  await click(button('发现模板')); await click(button('使用模板'));
  expect(host.querySelector<HTMLInputElement>('#personal-skill-title')?.value).toBe('轻装出行');
  expect(calls.some(c => c.method !== 'GET')).toBe(false);
});
it('草稿移除确认后刷新列表', async () => {
  await createSkill(); await click(button('管理')); await click(button('更多···')); await click(button('移除'));
  const dialog = [...host.querySelectorAll('[role=dialog]')].at(-1)!;
  await click([...dialog.querySelectorAll('button')].find(b => b.textContent === '移除')!);
  expect(items).toHaveLength(0);
  expect(calls.some(c => c.method === 'DELETE' && c.path.includes('expected_revision=1'))).toBe(true);
});

it('脚本只从详情显式试运行，结果不解锁启用', async () => {
  await createSkill();
  items[0].manifest.scripts = [{ id: 'calculate', entrypoint: 'run.py', description: '计算预算', examples: [{ input: { budget: 300 }, expected: {} }] }];
  await click(host.querySelector('[aria-label="刷新扩展"]')!); await click(button('管理'));
  expect(host.querySelector<HTMLTextAreaElement>('[aria-label="脚本输入 JSON"]')?.value).toContain('300');
  expect(button('在沙箱中运行').disabled).toBe(true); // 服务未就绪，不能从页面绕过。
  expect(button('同意权限并启用').disabled).toBe(true);
  expect(calls.some(c => c.path.endsWith('/try-script'))).toBe(false);
});
