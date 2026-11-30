import { Home } from "@/components/home";
import { PageHeader } from "@/components/page-header";

export default function HomePage() {
  return (
    <>
      <PageHeader title="Home" description="Runtime status and what needs your attention." />
      <Home />
    </>
  );
}
