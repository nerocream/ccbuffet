package app.ccbuffet.mobile

/** Never use a sender's file name to select a parser or a destination. */
internal object ParkFiles {
    fun type(header: ByteArray): String? {
        val s = header.toString(Charsets.ISO_8859_1)
        return when {
            s.startsWith("%PDF-") -> "pdf"
            s.startsWith("PK\u0003\u0004") || s.startsWith("PK\u0005\u0006") -> "cbz"
            s.startsWith("\u00ff\u00d8\u00ff") -> "jpg"
            s.startsWith("\u0089PNG\r\n\u001a\n") -> "png"
            s.startsWith("RIFF") && s.startsWith("WEBP", 8) -> "webp"
            s.startsWith("GIF87a") || s.startsWith("GIF89a") -> "gif"
            s.startsWith("BM") -> "bmp"
            s.startsWith("II*\u0000") || s.startsWith("MM\u0000*") ||
                s.startsWith("II+\u0000") || s.startsWith("MM\u0000+") -> "tiff"
            s.startsWith("ftyp", 4) && (s.contains("avif") || s.contains("avis")) -> "avif"
            s.startsWith("ftyp", 4) && listOf("heic","heix","hevc","hevx","mif1","msf1","heis","heim").any(s::contains) -> "heif"
            s.startsWith("\u0000\u0000\u0000\u000cjP  \r\n\u0087\n") || s.startsWith("\u00ffO\u00ffQ") -> "jp2"
            s.startsWith("qoif") -> "qoi"
            else -> null
        }
    }
}
