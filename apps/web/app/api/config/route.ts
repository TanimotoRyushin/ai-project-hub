export const dynamic = "force-dynamic";

export function GET() {
  return Response.json({
    demo: process.env.APP_MODE === "demo",
    sheets: (process.env.AUTH_PROVIDER || ((process.env.FIREBASE_PROJECT_ID || process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID) ? "firebase" : "sheets")) === "sheets",
    firebase: {
      apiKey: process.env.NEXT_PUBLIC_FIREBASE_API_KEY,
      authDomain: process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN,
      projectId: process.env.NEXT_PUBLIC_FIREBASE_PROJECT_ID,
      appId: process.env.NEXT_PUBLIC_FIREBASE_APP_ID,
    },
  }, { headers: { "Cache-Control": "no-store" } });
}
