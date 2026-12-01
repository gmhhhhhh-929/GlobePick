import { useEffect, useRef, useState } from "react";
import type { ChatAttachment } from "../types";
import Icon from "./Icon";
import "./imageAttachments.css";

type Draft = { key: string; file: File; url: string; image?: ChatAttachment; error?: string };
type Upload = (file: File, sessionId: string) => Promise<ChatAttachment>;
type Remove = (id: string) => Promise<void>;

export function useImageAttachments(sessionId: string, upload: Upload, remove: Remove) {
  const [items, setItems] = useState<Draft[]>([]);
  const [error, setError] = useState("");
  const current = useRef<Draft[]>([]);
  const generation = useRef(0);
  const queue = useRef(Promise.resolve());
  const update = (values: Draft[]) => { current.current = values; setItems(values); };
  useEffect(() => {
    generation.current++;
    current.current.forEach(item => { URL.revokeObjectURL(item.url); if (item.image) void remove(item.image.id).catch(() => {}); });
    update([]); setError("");
    return () => { generation.current++; };
  }, [sessionId]);
  useEffect(() => () => {
    current.current.forEach(item => { URL.revokeObjectURL(item.url); if (item.image) void remove(item.image.id).catch(() => {}); });
  }, [remove]);

  const send = (item: Draft) => {
    const epoch = generation.current;
    queue.current = queue.current.then(async () => {
      if (epoch !== generation.current || !current.current.some(i => i.key === item.key)) return;
      try {
        const image = await upload(item.file, sessionId);
        if (epoch !== generation.current || !current.current.some(i => i.key === item.key)) {
          await remove(image.id).catch(() => {}); return;
        }
        update(current.current.map(i => i.key === item.key ? { ...i, image, error: undefined } : i));
      } catch (reason) {
        if (epoch === generation.current) update(current.current.map(i => i.key === item.key ? { ...i, error: reason instanceof Error ? reason.message : "上传失败，请重试" } : i));
      }
    });
  };
  const add = (files: File[]) => {
    setError("");
    for (const file of files) {
      if (!/^image\/(jpeg|png|webp)$/.test(file.type)) { setError("请选择 JPG、PNG 或 WebP 静态图片"); continue; }
      if (file.size > 8 * 1024 * 1024) { setError("每张图片最多 8 MB"); continue; }
      if (current.current.length >= 3) { setError("每轮最多 3 张参考图"); break; }
      const item = { key: crypto.randomUUID(), file, url: URL.createObjectURL(file) };
      update([...current.current, item]); send(item);
    }
  };
  const drop = (key: string) => {
    const item = current.current.find(i => i.key === key);
    if (!item) return;
    update(current.current.filter(i => i.key !== key)); URL.revokeObjectURL(item.url);
    if (item.image) void remove(item.image.id).catch(() => setError("图片移除未完成，未发送附件会自动过期"));
  };
  const clearSent = () => { current.current.forEach(i => URL.revokeObjectURL(i.url)); update([]); setError(""); };
  const retry = (key: string) => {
    const item = current.current.find(i => i.key === key);
    if (item) { update(current.current.map(i => i.key === key ? { ...i, error: undefined } : i)); send(item); }
  };
  return { items, error, add, drop, retry, clearSent, blocked: items.some(i => !i.image), images: items.flatMap(i => i.image ? [i.image] : []) };
}

export function DraftImages({ draft, disabled }: { draft: ReturnType<typeof useImageAttachments>; disabled: boolean }) {
  return <>{draft.items.length > 0 && <div className="image-drafts" aria-label="待发送的参考图片">
    {draft.items.map(item => <div className={`image-draft ${item.error ? "has-error" : ""}`} key={item.key}>
      <img src={item.url} alt="待发送的商品参考图" />
      <button type="button" aria-label="移除参考图" disabled={disabled} onClick={() => draft.drop(item.key)}><Icon name="close" /></button>
      {!item.image && <span>{item.error ? <button type="button" title={item.error} onClick={() => draft.retry(item.key)}>重试</button> : "处理中"}</span>}
      {item.error && <small role="alert">{item.error}</small>}
    </div>)}
    <span className="image-drafts-caption">{draft.items.length}/3 · 查找图中相似好物</span>
  </div>}{draft.error && <p className="image-upload-error" role="alert">{draft.error}</p>}</>;
}

export type LoadImage = (id: string) => Promise<Blob>;
function SavedImage({ image, load, remove, disabled }: { image: ChatAttachment; load: LoadImage; remove?: Remove; disabled: boolean }) {
  const [url, setUrl] = useState("");
  const [status, setStatus] = useState("加载图片");
  const [deleted, setDeleted] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let disposed = false, objectUrl = "";
    if (!deleted) void load(image.id).then(blob => {
      if (!disposed) { objectUrl = URL.createObjectURL(blob); setUrl(objectUrl); setStatus(""); }
    }).catch(error => { if (!disposed) { setStatus(error instanceof Error ? error.message : "图片暂不可用"); setDeleted(error?.status === 410); } });
    return () => { disposed = true; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [image.id, load, deleted, attempt]);
  return <div className="saved-image">
    {url && !deleted ? <img src={url} alt="本轮商品参考图" /> : <button type="button" disabled={deleted} onClick={() => setAttempt(v => v + 1)}>{deleted ? "图片已删除" : status}</button>}
    {url && !deleted && remove && <button className="remove-saved-image" type="button" title="删除此图片" aria-label="删除此图片" disabled={disabled || busy} onClick={async () => {
      setBusy(true);
      try { await remove(image.id); setDeleted(true); setUrl(""); } catch { setStatus("删除失败，请重试"); } finally { setBusy(false); }
    }}><Icon name="close" /></button>}
    {url && status && <small role="alert">{status}</small>}
  </div>;
}

export function MessageImages({ images, load, remove, disabled = false }: { images?: ChatAttachment[]; load?: LoadImage; remove?: Remove; disabled?: boolean }) {
  if (!images?.length || !load) return null;
  return <div className="message-images">{images.map(image => <SavedImage key={image.id} image={image} load={load} remove={remove} disabled={disabled} />)}</div>;
}
