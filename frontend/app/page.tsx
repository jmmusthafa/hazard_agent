import { Ask } from "./ask";
import { Dashboard } from "./dashboard";

export default function Home() {
  return (
    <main className="mx-auto grid max-w-6xl gap-8 px-4 py-8 sm:px-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
      <Dashboard />
      <Ask />
      <footer className="border-t border-line pt-4 text-sm text-muted lg:col-span-2">
        Information from public feeds, which can be late or incomplete. This is not an official
        warning service. Follow the National Weather Service and local emergency officials. In an
        emergency, call 911.
      </footer>
    </main>
  );
}
