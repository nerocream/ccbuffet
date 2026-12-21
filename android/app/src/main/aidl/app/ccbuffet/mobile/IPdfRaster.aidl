package app.ccbuffet.mobile;

import android.os.ParcelFileDescriptor;

// Only scoped handles cross the boundary, never library paths or app credentials.
interface IPdfRaster {
    int[] inspect(in ParcelFileDescriptor pdf);
    int[] render(in ParcelFileDescriptor pdf, int index, int maxEdge,
                 in ParcelFileDescriptor target);
    boolean splice(in ParcelFileDescriptor pdf, in ParcelFileDescriptor replacements,
                   in ParcelFileDescriptor target, int expected, in int[] indices);
}
