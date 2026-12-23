import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

import { policies } from "./lib/policies";

const PUBLIC_PATHS = [...Object.keys(policies), "/pricing", "/workspace-demo", "/signup", "/login", "/", "/products/jaxfor-finance", "/jaxfor-finance.mp4", "/jaxfor-poster.jpg"];

export function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;

  // Allow public paths through
  if (PUBLIC_PATHS.some(p => pathname === p)) {
    return NextResponse.next();
  }

  // Check token cookie (set by auth.ts alongside localStorage)
  const token = request.cookies.get("clearbook_token")?.value;

  if (!token) {
    const loginUrl = new URL("/login", request.url);
    loginUrl.searchParams.set("next", pathname);
    return NextResponse.redirect(loginUrl);
  }

  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico|api).*)"],
};