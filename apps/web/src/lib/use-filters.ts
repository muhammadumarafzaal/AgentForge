import { usePathname, useRouter, useSearchParams } from "next/navigation";

/** Filters live in the address, so a reload, the back button and a shared link keep them. */
export function useFilters() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const change = (changes: Record<string, string | null>) => {
    // Read again: several inputs can change before the page has rendered.
    const next = new URLSearchParams(window.location.search);
    for (const [name, value] of Object.entries(changes)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    router.replace(`${pathname}?${next}`, { scroll: false });
  };
  return { params: new URLSearchParams(params), change };
}
