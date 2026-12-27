/*
 * Monitors that touch, for xfreerdp3 /multimon, loaded with LD_PRELOAD.
 *
 * KDE's XWayland gives X11 programs every output's position and size rounded
 * each on its own, after multiplying them by the largest scale when legacy
 * applications "apply scaling themselves".  A monitor whose logical width is
 * not a whole number then ends a few pixels before its neighbour starts, or
 * after it: 2560 pixels at 150 % are 1706.67 logical pixels, which at 170 %
 * round to 2901, while the monitor beside it starts at 1707 * 1.7 = 2902.
 * FreeRDP 3 refuses a layout with gaps or overlaps ("Monitor configuration
 * has gaps!") and does not connect at all.
 *
 * This library wraps XRRGetMonitors and XineramaQueryScreens, which xfreerdp3
 * reads the monitors with, and gives edges that miss each other by at most
 * SNAP pixels one shared position.  Layouts without such edges are passed on as
 * they are, with wider gaps and overlaps too: somebody arranged them that way.
 *
 * URDP_JOIN_MONITORS says which monitors the session uses: their indexes as in
 * /monitors:, or nothing for all of them.  The others are left alone, and so
 * is everything when it is not set or names a single monitor.
 *
 * The X11 structures are declared here as Xrandr.h and Xinerama.h lay them
 * out, so that building needs no X11 headers.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <limits.h>
#include <stdlib.h>

/* KDE places outputs on whole logical pixels, but a logical size need not be
 * one, and the largest scale (at most 3) multiplies what is left over. */
#define SNAP 4
#define MAX_MONITORS 16

typedef struct {
	unsigned long name; /* Atom */
	int primary;        /* Bool */
	int automatic;      /* Bool */
	int noutput;
	int x;
	int y;
	int width;
	int height;
	int mwidth;
	int mheight;
	unsigned long* outputs; /* RROutput* */
} MonitorInfo;            /* XRRMonitorInfo */

typedef struct {
	int screen_number;
	short x_org;
	short y_org;
	short width;
	short height;
} ScreenInfo;             /* XineramaScreenInfo */

typedef struct {
	long x, y, w, h;
} Box;

static int overlap(long a0, long a1, long b0, long b1)
{
	return a0 < b1 && b0 < a1;
}

/* Whether an edge misses the one facing it by 1 to SNAP pixels. */
static int apart(const Box* box, int count)
{
	for (int i = 0; i < count; i++) {
		for (int j = 0; j < count; j++) {
			const Box *a = &box[i], *b = &box[j];
			long x = b->x - (a->x + a->w), y = b->y - (a->y + a->h);
			if (i == j)
				continue;
			if ((x && labs(x) <= SNAP && overlap(a->y, a->y + a->h, b->y, b->y + b->h)) ||
			    (y && labs(y) <= SNAP && overlap(a->x, a->x + a->w, b->x, b->x + b->w)))
				return 1;
		}
	}
	return 0;
}

/* start and end are the edges of the monitors along one axis.  Those within
 * SNAP pixels of the next one all move to where the first monitor among them
 * starts, and with even set to an even position.  They stay in order, so no
 * monitors part and none come to overlap. */
static void share(long* start, long* end, int count, int even)
{
	long* edge[2 * MAX_MONITORS];
	int starts[2 * MAX_MONITORS];
	int n = 2 * count;
	for (int i = 0; i < n; i++) { /* sort by position */
		long* e = i < count ? &start[i] : &end[i - count];
		int j = i;
		for (; j > 0 && *e < *edge[j - 1]; j--) {
			edge[j] = edge[j - 1];
			starts[j] = starts[j - 1];
		}
		edge[j] = e;
		starts[j] = i < count;
	}
	for (int i = 0, next; i < n; i = next) {
		long last = *edge[i], line = 0;
		int found = 0;
		for (next = i; next < n && *edge[next] - last <= SNAP; next++) {
			last = *edge[next];
			if (starts[next] && !found) {
				line = last;
				found = 1;
			}
		}
		if (!found)
			line = last;
		if (even)
			line -= line & 1;
		for (int j = i; j < next; j++)
			*edge[j] = line;
	}
}

/* Closes the gaps and overlaps of up to SNAP pixels.  Vertical edges go to even
 * positions, because some servers cannot do with a monitor of an odd width. */
static void touch(Box* box, int count)
{
	long x0[MAX_MONITORS], x1[MAX_MONITORS], y0[MAX_MONITORS], y1[MAX_MONITORS];
	if (!apart(box, count))
		return;
	for (int i = 0; i < count; i++) {
		x0[i] = box[i].x;
		x1[i] = box[i].x + box[i].w;
		y0[i] = box[i].y;
		y1[i] = box[i].y + box[i].h;
	}
	share(x0, x1, count, 1);
	share(y0, y1, count, 0);
	for (int i = 0; i < count; i++)
		box[i] = (Box){ x0[i], y0[i], x1[i] - x0[i], y1[i] - y0[i] };
}

/* Puts the indexes of the monitors the session uses into index and returns how
 * many there are; fewer than two leave nothing to join. */
static int used(int* index, int count)
{
	const char* s = getenv("URDP_JOIN_MONITORS");
	int n = 0;
	if (!s || count < 2 || count > MAX_MONITORS)
		return 0;
	if (!*s) {
		for (; n < count; n++)
			index[n] = n;
		return n;
	}
	/* Not strtol: built with a new glibc it would need that glibc to load. */
	while (n < count && *s >= '0' && *s <= '9') {
		int i = 0;
		for (; *s >= '0' && *s <= '9'; s++)
			if (i <= MAX_MONITORS)
				i = i * 10 + (*s - '0');
		if (i < count)
			index[n++] = i;
		if (*s == ',')
			s++;
	}
	return n;
}

typedef MonitorInfo* (*GetMonitorsFn)(void*, unsigned long, int, int*);
typedef ScreenInfo* (*QueryScreensFn)(void*, int*);

MonitorInfo* XRRGetMonitors(void* display, unsigned long window, int active, int* count)
{
	static GetMonitorsFn real;
	if (!real)
		real = (GetMonitorsFn)dlsym(RTLD_NEXT, "XRRGetMonitors");
	if (!real) {
		if (count)
			*count = 0;
		return NULL;
	}
	MonitorInfo* list = real(display, window, active, count);
	int index[MAX_MONITORS];
	int n = list && count ? used(index, *count) : 0;
	if (n < 2)
		return list;
	Box box[MAX_MONITORS];
	for (int i = 0; i < n; i++) {
		const MonitorInfo* m = &list[index[i]];
		box[i] = (Box){ m->x, m->y, m->width, m->height };
	}
	touch(box, n);
	for (int i = 0; i < n; i++) {
		MonitorInfo* m = &list[index[i]];
		m->x = (int)box[i].x;
		m->y = (int)box[i].y;
		m->width = (int)box[i].w;
		m->height = (int)box[i].h;
	}
	return list;
}

ScreenInfo* XineramaQueryScreens(void* display, int* count)
{
	static QueryScreensFn real;
	if (!real)
		real = (QueryScreensFn)dlsym(RTLD_NEXT, "XineramaQueryScreens");
	if (!real) {
		if (count)
			*count = 0;
		return NULL;
	}
	ScreenInfo* list = real(display, count);
	int index[MAX_MONITORS];
	int n = list && count ? used(index, *count) : 0;
	if (n < 2)
		return list;
	Box box[MAX_MONITORS];
	for (int i = 0; i < n; i++) {
		const ScreenInfo* m = &list[index[i]];
		box[i] = (Box){ m->x_org, m->y_org, m->width, m->height };
	}
	touch(box, n);
	for (int i = 0; i < n; i++) {
		ScreenInfo* m = &list[index[i]];
		if (box[i].x < SHRT_MIN || box[i].y < SHRT_MIN || box[i].x > SHRT_MAX ||
		    box[i].y > SHRT_MAX || box[i].w > SHRT_MAX || box[i].h > SHRT_MAX)
			continue;
		m->x_org = (short)box[i].x;
		m->y_org = (short)box[i].y;
		m->width = (short)box[i].w;
		m->height = (short)box[i].h;
	}
	return list;
}
