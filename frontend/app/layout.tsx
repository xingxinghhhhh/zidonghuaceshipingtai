import "./globals.css";
import AuthBar from "./auth-bar";

export const metadata = { title: "Enterprise TestOps", description: "N1 API test operations" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="zh-CN"><body><AuthBar />{children}</body></html>;
}
