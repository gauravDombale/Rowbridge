import Link from "next/link";

export default function NotFound() {
  return (
    <div className="grid justify-items-start gap-4">
      <h1 className="font-semibold text-3xl">There is no page here</h1>
      <Link href="/" className="button">
        Start an import
      </Link>
    </div>
  );
}
