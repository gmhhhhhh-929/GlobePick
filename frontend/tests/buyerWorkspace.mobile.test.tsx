// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import BuyerWorkspace, { type WorkspaceRequest } from "../src/components/BuyerWorkspace";

let root: Root, host: HTMLDivElement;
let preferences: { memory_id: string; version: number; kind: string; statement: string }[];
let requests: { path: string; method?: string; body?: Record<string, unknown> }[];
let failWrite = false;
const request: WorkspaceRequest = async (path, method, body) => {
  requests.push({ path, method, body });
  if (!method) return { preferences };
  if (failWrite) throw new Error("保存失败，请重试");
  if (method === "DELETE") preferences = [];
  else preferences = [{ memory_id: "memory-1", version: 2, kind: String(body?.kind), statement: String(body?.statement) }];
  return {};
};

beforeEach(() => {
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("innerWidth", 390);
  preferences = [{ memory_id: "memory-1", version: 1, kind: "like", statement: "喜欢蓝色" }];
  requests = []; failWrite = false;
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals();
});
async function mount() {
  await act(async () => root.render(<BuyerWorkspace mode="preferences" busy={false} request={request} onSkillsChanged={async () => {}} />));
}
async function click(element: Element | null) {
  expect(element).not.toBeNull();
  await act(async () => element!.dispatchEvent(new MouseEvent("click", { bubbles: true })));
}
async function fill(value: string) {
  await act(async () => {
    const input = host.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
async function submit() {
  await act(async () => host.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
}

it("手机偏好先显示已保存列表，编辑保存携带版本且关闭弹层", async () => {
  await mount();
  expect(host.textContent).toContain("喜欢蓝色");
  expect(host.querySelector("textarea")).toBeNull();
  await click(host.querySelector('[aria-label="编辑偏好：喜欢蓝色"]'));
  expect(host.querySelector('[role="dialog"]')).not.toBeNull();
  expect(host.querySelector("textarea")!.value).toBe("喜欢蓝色");
  await fill("偏爱轻便的通勤包"); await submit();
  expect(requests.find(item => item.method === "POST")?.body).toEqual({
    kind: "like", statement: "偏爱轻便的通勤包", previous_statement: "喜欢蓝色", memory_id: "memory-1", expected_version: 1,
  });
  expect(host.querySelector('[role="dialog"]')).toBeNull();
  expect(host.textContent).toContain("偏爱轻便的通勤包");
});

it("手机保存失败保留输入与错误，重试成功后刷新列表", async () => {
  await mount(); await click(host.querySelector(".workspace-new")); await fill("不要真皮材质");
  failWrite = true; await submit();
  expect(host.querySelector("textarea")!.value).toBe("不要真皮材质");
  expect(host.querySelector('[role="dialog"] [role="alert"]')?.textContent).toContain("保存失败");
  failWrite = false; await submit();
  expect(host.querySelector('[role="dialog"]')).toBeNull();
  expect(host.textContent).toContain("不要真皮材质");
});

it("手机关闭编辑恢复入口焦点，删除偏好不会打开空编辑器", async () => {
  await mount();
  const add = host.querySelector<HTMLButtonElement>(".workspace-new")!;
  add.focus(); await click(add);
  await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
  expect(document.activeElement).toBe(add);
  expect(host.querySelector('[role="dialog"]')).toBeNull();
  await click(host.querySelector('[aria-label="删除偏好：喜欢蓝色"]'));
  expect(host.querySelector('[role="dialog"]')).toBeNull();
  expect(host.querySelector("textarea")).toBeNull();
  expect(host.textContent).toContain("这里还没有长期偏好");
});
