import "./style.css";
export const metadata = {
  title: "Pivot | Data analyst",
  description: "Explore a CSV with bounded analytical tools.",
};
export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
