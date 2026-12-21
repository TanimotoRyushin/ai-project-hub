import Hub from "../../hub";

export default async function WorkspacePage({ params }: { params: Promise<{ workspace_id: string }> }) {
  return <Hub workspaceId={(await params).workspace_id} />;
}
