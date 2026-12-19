# Image / performance fixes

Files to copy into your repo's `frontend/` folder (same paths):

1. next.config.js           - image optimizer allowlist (was "**"), WebP, 30-day cache,
                              asset bucket now comes from NEXT_PUBLIC_ASSET_URL
                              (fallback: woknbunassets.s3.eu-north-1). CHECK this bucket is right.
2. components/ItemCard.js   - menu photos via next/image (resized, WebP, lazy-loaded)
3. components/DealCard.js   - same for deal photos
4. components/Header.js     - header logo loaded from the S3 bucket via asset()
5. public/banners/          - whole folder: slide 1 PNG layers converted to WebP (1.25 MB -> 173 KB)
                              and 1.html updated to match

Then run:
    npm install sharp
    npm run build
    restart the frontend (new files in public/ are only served after a restart)

NOT fixed here: "Black Pepper Chicken" photo (its image points to
woknbun.com/images/MainCourse/blackpepper.png, which does not exist) - upload the
photo to S3 and update that item's image in your admin/database.
