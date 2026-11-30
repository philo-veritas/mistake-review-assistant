export const MAX_IMAGE_BYTES = 1_000_000;

function dataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("图片读取失败。"));
    reader.readAsDataURL(blob);
  });
}

async function loadImage(item) {
  const image = new Image();
  await new Promise((resolve, reject) => {
    image.onload = resolve;
    image.onerror = () => reject(new Error(`${item.file.name} 无法读取，请转换图片格式。`));
    image.src = item.preview;
  });
  return image;
}

// Top 20% and bottom 10% of a page, stacked: enough to read the header
// student ID and a printed page number at a fraction of a full page's cost.
export async function headerFooterStrip(item) {
  const image = await loadImage(item);
  const { naturalWidth: width, naturalHeight: height } = image;
  const scale = Math.min(1, 1024 / width);
  const top = Math.round(height * 0.2);
  const bottom = Math.round(height * 0.1);
  const gap = 6;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("浏览器无法处理图片。");
  try {
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round((top + bottom) * scale) + gap);
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, width, top, 0, 0, canvas.width, Math.round(top * scale));
    ctx.fillStyle = "#999";
    ctx.fillRect(0, Math.round(top * scale) + 2, canvas.width, 2);
    ctx.drawImage(image, 0, height - bottom, width, bottom,
      0, Math.round(top * scale) + gap, canvas.width, Math.round(bottom * scale));
    const blob = await new Promise((resolve, reject) => {
      canvas.toBlob((result) => result ? resolve(result) : reject(new Error("浏览器无法压缩图片。")), "image/jpeg", 0.75);
    });
    if (blob.size > MAX_IMAGE_BYTES) throw new Error(`${item.file.name} 页眉区域过大，请更换图片。`);
    return await dataUrl(blob);
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}

export async function compressedDataUrl(item, batch) {
  const image = await loadImage(item);
  const maxEdge = batch ? 1280 : 1600;
  const originalEdge = Math.max(image.naturalWidth, image.naturalHeight);
  const keepOriginal = originalEdge <= maxEdge && item.file.size <= MAX_IMAGE_BYTES;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("浏览器无法处理图片。");
  let edge = Math.min(maxEdge, originalEdge);
  try {
    while (true) {
      const scale = edge / originalEdge;
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      for (const quality of [batch ? 0.72 : 0.82, 0.65]) {
        const blob = await new Promise((resolve, reject) => {
          canvas.toBlob(
            (result) => result ? resolve(result) : reject(new Error("浏览器无法压缩图片。")),
            "image/jpeg",
            quality,
          );
        });
        if (keepOriginal && item.file.size <= blob.size) return await dataUrl(item.file);
        if (blob.size <= MAX_IMAGE_BYTES) return await dataUrl(blob);
      }
      // Stop before repeatedly shrinking a worksheet makes its text unreadable.
      if (edge <= 800) break;
      edge = Math.max(800, Math.floor(edge * 0.85));
    }
    throw new Error(`${item.file.name} 无法压缩到 1 MB 以内，请更换图片。`);
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}
