interface TopbarProps {
  title: string;
  subtitle?: string;
  actions?: React.ReactNode;
}

export function Topbar({ title, subtitle, actions }: TopbarProps) {
  return (
    <header className="workspace-header">
      <div className="workspace-heading">
        <h1>{title}</h1>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {actions && <div className="workspace-actions">{actions}</div>}
    </header>
  );
}

export function WorkspaceLoading({ title }: Pick<TopbarProps, "title">) {
  return (
    <div role="status">
      <Topbar title={title} subtitle="Loading…" />
      <div className="workspace-progress" aria-hidden />
    </div>
  );
}
