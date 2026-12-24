"use client";

import { AuditLogSettings } from "@/components/settings/audit-log";
import { MembersSettings } from "@/components/settings/members";
import { OrganizationSettings, ProfileSettings } from "@/components/settings/profile";
import { WorkspacesSettings } from "@/components/settings/workspaces";
import { PageHeader } from "@/components/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useSession } from "@/lib/session";

export default function SettingsPage() {
  const { can } = useSession();
  const tabs = [
    { value: "profile", label: "Profile", content: <ProfileSettings /> },
    { value: "organization", label: "Organization", content: <OrganizationSettings /> },
    { value: "members", label: "Members", content: <MembersSettings /> },
    { value: "workspaces", label: "Workspaces", content: <WorkspacesSettings /> },
    ...(can("audit:read")
      ? [{ value: "audit", label: "Audit log", content: <AuditLogSettings /> }]
      : []),
  ];
  return (
    <>
      <PageHeader title="Settings" />
      <Tabs defaultValue="profile">
        <TabsList variant="line" className="mb-6 w-full justify-start overflow-x-auto border-b">
          {tabs.map((tab) => (
            <TabsTrigger key={tab.value} value={tab.value}>
              {tab.label}
            </TabsTrigger>
          ))}
        </TabsList>
        {tabs.map((tab) => (
          <TabsContent key={tab.value} value={tab.value}>
            {tab.content}
          </TabsContent>
        ))}
      </Tabs>
    </>
  );
}
