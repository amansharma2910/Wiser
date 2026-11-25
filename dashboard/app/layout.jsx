import "./globals.css";

export const metadata = {
  title: "Wiser",
  description: "Your Wiser course: progress and settings.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <head>
        <meta name="viewport" content="width=device-width, initial-scale=1" />
      </head>
      <body>{children}</body>
    </html>
  );
}
