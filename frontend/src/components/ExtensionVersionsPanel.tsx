import { useEffect, useRef, useState } from 'react';
import type { WorkspaceRequest } from './BuyerWorkspace';
import Modal from './Modal';

type Version = { version: number; created_at: string; manifest: Record<string, unknown> };
type Props = {
  request: WorkspaceRequest;
  id: string;
  revision: number;
  refresh: () => Promise<void>;
  disabled?: boolean;
  onCheck: () => Promise<unknown>;
  onRemove: () => void;
};

export default function ExtensionVersionsPanel({ request, id, revision, refresh, disabled = false, onCheck, onRemove }: Props) {
  const [open, setOpen] = useState(false), [showVersions, setShowVersions] = useState(false);
  const [versions, setVersions] = useState<Version[]>([]), [comparison, setComparison] = useState('');
  const [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const menu = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: PointerEvent) => {
      if (!menu.current?.contains(event.target as Node)) setOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault(); event.stopPropagation();
      setOpen(false); trigger.current?.focus();
    };
    document.addEventListener('pointerdown', closeOutside);
    document.addEventListener('keydown', closeOnEscape, true);
    return () => {
      document.removeEventListener('pointerdown', closeOutside);
      document.removeEventListener('keydown', closeOnEscape, true);
    };
  }, [open]);

  const download = async () => {
    setBusy(true); setError('');
    try {
      const data = await request(`/extensions/${id}/export`, 'POST', { expected_revision: revision });
      const raw = Uint8Array.from(atob(String(data.data_base64)), c => c.charCodeAt(0));
      const url = URL.createObjectURL(new Blob([raw], { type: 'application/zip' }));
      const link = document.createElement('a'); link.href = url; link.download = String(data.filename); link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { setError(e instanceof Error ? e.message : '导出失败'); }
    finally { setBusy(false); }
  };
  const readVersions = async () => {
    setOpen(false); setShowVersions(true); setVersions([]); setComparison(''); setBusy(true); setError('');
    try { const data = await request(`/extensions/${id}/versions`); setVersions(data.versions as Version[]); }
    catch (e) { setError(e instanceof Error ? e.message : '读取失败'); }
    finally { setBusy(false); }
  };

  return <div className="extension-management" ref={menu}>
    <button ref={trigger} aria-expanded={open} disabled={disabled || busy} onClick={() => setOpen(value => !value)}>更多<span aria-hidden="true">···</span></button>
    {open && <div className="extension-management-menu" role="group" aria-label="更多扩展操作">
      <button onClick={() => { setOpen(false); void onCheck(); }}>检查当前版本</button>
      <button onClick={() => { setOpen(false); void download(); }}>导出扩展包</button>
      <button onClick={() => void readVersions()}>版本记录</button>
      <button className="extension-remove-action" onClick={() => { setOpen(false); onRemove(); }}>移除</button>
    </div>}
    {error && !showVersions && <p role="alert" className="extensions-error">{error}</p>}
    {showVersions && <Modal title="版本记录" onClose={() => setShowVersions(false)}>
      <div className="extension-version-dialog"><h2>版本记录</h2><p className="extensions-help">恢复后保存为新草稿，重新评测再启用。</p>
        {busy && <p className="extensions-help" role="status">正在处理…</p>}
        {versions.map(v => <div className="extension-version-row" key={v.version}>
          <span>v{v.version}</span><time>{new Date(v.created_at).toLocaleString()}</time>
          <button disabled={busy || disabled} onClick={() => {
            const latest = versions[0];
            const changes = Object.keys(latest.manifest).filter(k => JSON.stringify(latest.manifest[k]) !== JSON.stringify(v.manifest[k]));
            setComparison(changes.length ? changes.map(k => k + '\n旧版：' + JSON.stringify(v.manifest[k], null, 2) + '\n当前：' + JSON.stringify(latest.manifest[k], null, 2)).join('\n\n') : '与当前草稿相同');
          }}>比较</button>
          <button disabled={busy || disabled} onClick={async () => {
            setBusy(true); setError('');
            try {
              await request(`/extensions/${id}/restore`, 'POST', { expected_revision: revision, version: v.version });
              await refresh(); setShowVersions(false);
            } catch (e) { setError(e instanceof Error ? e.message : '恢复失败'); }
            finally { setBusy(false); }
          }}>恢复为草稿</button>
        </div>)}
        {comparison && <pre>{comparison}</pre>}
        {error && <p role="alert" className="extensions-error">{error}</p>}
      </div>
    </Modal>}
  </div>;
}
