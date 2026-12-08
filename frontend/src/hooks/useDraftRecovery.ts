import { useCallback, useEffect, useState } from "react";
import {
  type EmergencyDraftRecord,
  clearEmergencyDraft,
  readEmergencyDraft,
  registerDirtyDraftProvider,
} from "../api/client";

export function useDraftRecovery<T>(
  draftKey: string,
  route: string,
  isDirty: boolean,
  getPayload: () => T,
  expectedUpdatedAt?: string | null,
) {
  const [pendingRecovery, setPendingRecovery] = useState<EmergencyDraftRecord<T> | null>(() =>
    readEmergencyDraft<T>(draftKey),
  );

  useEffect(() => {
    setPendingRecovery(readEmergencyDraft<T>(draftKey));
  }, [draftKey]);

  useEffect(() => {
    return registerDirtyDraftProvider(() => {
      if (!isDirty) return null;
      return {
        key: draftKey,
        route,
        payload: getPayload(),
        expectedUpdatedAt: expectedUpdatedAt ?? null,
      };
    });
  }, [draftKey, route, isDirty, getPayload, expectedUpdatedAt]);

  const dismissRecovery = useCallback(() => {
    clearEmergencyDraft(draftKey);
    setPendingRecovery(null);
  }, [draftKey]);

  return { pendingRecovery, dismissRecovery };
}
