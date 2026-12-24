"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { ConfirmButton } from "@/components/confirm-button";
import { ErrorState, ListSkeleton } from "@/components/states";
import { api, errorMessage, type Device } from "@/lib/api";
import { deviceName, formatRelative } from "@/lib/format";

export function DevicesSettings() {
  const queryClient = useQueryClient();
  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: () => api.get<Device[]>("/auth/sessions"),
  });
  const signOut = useMutation({
    mutationFn: (id: string) => api.delete(`/auth/sessions/${id}`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["devices"] }),
    onError: (error) => void toast.error(errorMessage(error)),
  });
  return (
    <section aria-labelledby="devices" className="max-w-2xl">
      <h2 id="devices" className="mb-3 font-medium">
        Signed-in devices
      </h2>
      {devices.error ? (
        <ErrorState error={devices.error} onRetry={() => void devices.refetch()} />
      ) : !devices.data ? (
        <ListSkeleton rows={2} />
      ) : (
        <ul className="divide-y rounded-lg border">
          {devices.data.map((device) => {
            const name = deviceName(device.user_agent);
            return (
              <li key={device.id} className="flex items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium">{name}</p>
                  <p className="text-sm text-muted-foreground">
                    {device.current
                      ? "This device"
                      : `Last active ${formatRelative(device.last_used_at)}`}
                  </p>
                </div>
                {!device.current && (
                  <ConfirmButton
                    label="Sign out"
                    aria-label={`Sign out ${name}`}
                    title={`Sign out ${name}?`}
                    description="That device has to sign in again."
                    onConfirm={() => signOut.mutate(device.id)}
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
