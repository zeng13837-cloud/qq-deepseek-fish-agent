import { useEffect, useState } from "react";
import { fetchProtectedBlob } from "../api/client";

export interface ProtectedBlobState {
  url: string | null;
  contentType: string | null;
  loading: boolean;
  error: string | null;
}

export function useProtectedBlobUrl(path: string | null): ProtectedBlobState {
  const [state, setState] = useState<ProtectedBlobState>({
    url: null,
    contentType: null,
    loading: Boolean(path),
    error: null,
  });

  useEffect(() => {
    if (!path) {
      setState({ url: null, contentType: null, loading: false, error: null });
      return;
    }

    let cancelled = false;
    let objectUrl: string | null = null;
    const controller = new AbortController();
    setState({ url: null, contentType: null, loading: true, error: null });

    fetchProtectedBlob(path, { signal: controller.signal })
      .then(({ blob, contentType }) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setState({ url: objectUrl, contentType, loading: false, error: null });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setState({
          url: null,
          contentType: null,
          loading: false,
          error: err instanceof Error ? err.message : "附件预览加载失败",
        });
      });

    return () => {
      cancelled = true;
      controller.abort();
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [path]);

  return state;
}
