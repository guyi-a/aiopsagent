import { Sidebar } from "@/components/Sidebar";
import { ChatStream } from "@/components/ChatStream";
import { OpsPanel } from "@/components/OpsPanel";

export default function App() {
  return (
    <div className="app-shell grid h-dvh min-h-0 min-w-[1180px] grid-cols-[300px_minmax(640px,1fr)_360px] overflow-hidden">
      <div className="noise" aria-hidden />
      <Sidebar />
      <ChatStream />
      <OpsPanel />
    </div>
  );
}
