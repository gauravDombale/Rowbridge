import type { Metadata } from "next";
import { ImportPage } from "@/components/import-page";

export const metadata: Metadata = { title: "Import" };

export default async function Page({ params }: PageProps<"/imports/[id]">) {
  const { id } = await params;
  return <ImportPage id={id} />;
}
