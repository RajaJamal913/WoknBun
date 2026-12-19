/** @type {import('next').NextConfig} */

// Hostnames the Next.js image optimizer is allowed to fetch from.
// (Previously "**", which lets anyone use your server to resize any image on the internet.)
const hostOf = (url) => {
  try {
    return new URL(url).hostname;
  } catch {
    return null;
  }
};

const ASSET_URL = process.env.NEXT_PUBLIC_ASSET_URL || "https://woknbunassets.s3.eu-north-1.amazonaws.com";

const imageHosts = [
  "**.amazonaws.com", // any S3 bucket / region (covers the bucket you actually use)
  "woknbun.com",
  "www.woknbun.com",
  hostOf(ASSET_URL),
  hostOf(process.env.NEXT_PUBLIC_API_URL), // Django media files, if image_url points there
].filter(Boolean);

const nextConfig = {
  env: {
    NEXT_PUBLIC_ASSET_URL: ASSET_URL,
  },
  images: {
    remotePatterns: [...new Set(imageHosts)].map((hostname) => ({ protocol: "https", hostname })),
    formats: ["image/webp"], // webp is much lighter than the original PNGs; avif costs a lot of CPU on a small server
    minimumCacheTTL: 60 * 60 * 24 * 30, // keep optimized images for 30 days
  },
};

module.exports = nextConfig;
