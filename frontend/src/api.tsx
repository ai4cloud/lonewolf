import { useState, useEffect, ReactNode } from "react";

export async function api<T>(
  path: string,
  payload?: unknown,
  method = payload === undefined ? "GET" : "POST"
): Promise<T> {
  const r = await fetch("/api/" + path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!r.ok)
    throw Error(
      r.status === 422 ? "请核对代码、批次及可用余量" : "本地服务暂时不可用"
    );
  return r.json();
}

export function Load<T>({
  path,
  children,
}: {
  path: string;
  children: (data: T) => ReactNode;
}) {
  const [state, set] = useState<{ path: string; value?: T; error?: boolean }>({
    path: "",
  });
  const [retry, refresh] = useState(0);
  useEffect(() => {
    let active = true;
    set({ path });
    api<T>(path).then(
      (value) => active && set({ path, value }),
      () => active && set({ path, error: true })
    );
    return () => {
      active = false;
    };
  }, [path, retry]);
  if (state.path === path && state.error)
    return (
      <p role="alert">
        读取失败 <button onClick={() => refresh(retry + 1)}>重试</button>
      </p>
    );
  if (state.path !== path || state.value === undefined)
    return <p role="status">正在读取本地记录…</p>;
  return children(state.value);
}

export function fmt(n?: number | null, scale = 1) {
  return n == null ? "—" : (n * scale).toFixed(3);
}
export type Run = {
  run_id: string;
  run_date: string;
  session_type: string;
  report_version: number;
  rules_version: string;
};
