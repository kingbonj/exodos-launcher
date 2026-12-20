/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Static widescreen artwork for SDL 1.2 / OpenGL DOSBox.
 * Local to the emulator started by the launcher. In windowed mode the
 * normal swap path is unchanged. No screen reads or desktop windows.
 */
#define _GNU_SOURCE
#define GL_GLEXT_PROTOTYPES
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <SDL/SDL_video.h>
#include <GL/gl.h>
#include <GL/glx.h>

/* These GTK runtime functions use only opaque references. */
typedef struct _GdkPixbuf GdkPixbuf;
extern void *gdk_pixbuf_get_file_info(const char *, int *, int *);
extern GdkPixbuf *gdk_pixbuf_new_from_file_at_scale(const char *, int, int, int, void *);
extern unsigned char *gdk_pixbuf_get_pixels(const GdkPixbuf *);
extern int gdk_pixbuf_get_width(const GdkPixbuf *);
extern int gdk_pixbuf_get_height(const GdkPixbuf *);
extern int gdk_pixbuf_get_rowstride(const GdkPixbuf *);
extern int gdk_pixbuf_get_n_channels(const GdkPixbuf *);
extern void g_object_unref(void *);

static GLuint picture;
static GLXContext context;
static int iw, ih, failed, debug;
static int solid, plain;
static GLfloat solid_rgb[3];
static void (*swap_buffers)(void);

static void select_color(void) {
    const char *hex = getenv("EXODOS_PANEL_COLOR");
    if (!hex || strlen(hex)!=7 || hex[0]!='#') return;
    unsigned int rgb=0;
    for (int i=1; i<7; i++) {
        unsigned int digit;
        if (hex[i]>='0' && hex[i]<='9') digit=hex[i]-'0';
        else if (hex[i]>='a' && hex[i]<='f') digit=hex[i]-'a'+10;
        else if (hex[i]>='A' && hex[i]<='F') digit=hex[i]-'A'+10;
        else return;
        rgb=(rgb<<4)|digit;
    }
    solid=1;
    plain=(rgb==0);
    solid_rgb[0]=((rgb>>16)&255)/255.f;
    solid_rgb[1]=((rgb>>8)&255)/255.f;
    solid_rgb[2]=(rgb&255)/255.f;
}

static int upload_picture(void) {
    const char *path = getenv("EXODOS_PANEL_IMAGE");
    if (!path || !*path) return 0;
    int x = 0, y = 0;
    if (!gdk_pixbuf_get_file_info(path, &x, &y) || x<2 || y<1) return 0;
    GdkPixbuf *image = gdk_pixbuf_new_from_file_at_scale(path, x>3840?3840:x,
                                                        y>2160?2160:y, 1, NULL);
    if (!image) return 0;
    iw = gdk_pixbuf_get_width(image);
    ih = gdk_pixbuf_get_height(image);
    const int channels = gdk_pixbuf_get_n_channels(image);
    const int stride = gdk_pixbuf_get_rowstride(image);
    const int alignment = stride==iw*channels ? 1 : 4;
    if (iw < 2 || ih < 1 || (channels != 3 && channels != 4) ||
        (alignment==4 && stride != ((iw*channels+3)&~3))) {
        g_object_unref(image);
        return 0;
    }
    GLint pbo = 0;
    glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING, &pbo);
    if (pbo) glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
    glPushClientAttrib(GL_CLIENT_PIXEL_STORE_BIT);
    glPixelStorei(GL_UNPACK_ALIGNMENT,alignment);
    glPixelStorei(GL_UNPACK_ROW_LENGTH,0);
    glPixelStorei(GL_UNPACK_SKIP_ROWS,0);
    glPixelStorei(GL_UNPACK_SKIP_PIXELS,0);
    glGenTextures(1,&picture);
    glBindTexture(GL_TEXTURE_2D,picture);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D,0,GL_RGB8,iw,ih,0,channels==4?GL_RGBA:GL_RGB,
                 GL_UNSIGNED_BYTE,gdk_pixbuf_get_pixels(image));
    GLint actual = 0;
    glGetTexLevelParameteriv(GL_TEXTURE_2D,0,GL_TEXTURE_WIDTH,&actual);
    glPopClientAttrib();
    if (pbo) glBindBuffer(GL_PIXEL_UNPACK_BUFFER,pbo);
    g_object_unref(image);
    if (debug) fprintf(stderr,"Side art texture %dx%d\n",iw,ih);
    return actual==iw;
}

static void panel(int left, int right, int height, int side) {
    /* Fit to height, anchoring the outer edges. Portrait art is a diptych.
       A landscape picture displays as a continuous scene behind the game. */
    const double span = (double)(right-left)*ih/(height*iw);
    const double u = fmin(0.5,span);
    const double dy = span>0.5 ? (1.-.5/span)*.5 : 0.;
    const double u0 = side ? 1.-u : 0.;
    glTexCoord2d(u0,dy);       glVertex2i(left,0);
    glTexCoord2d(u0+u,dy);     glVertex2i(right,0);
    glTexCoord2d(u0+u,1.-dy);  glVertex2i(right,height);
    glTexCoord2d(u0,1.-dy);    glVertex2i(left,height);
}

static void rectangle(int left, int right, int height) {
    glVertex2i(left,0);
    glVertex2i(right,0);
    glVertex2i(right,height);
    glVertex2i(left,height);
}

static void draw_sides(void) {
    if (plain) return;
    SDL_Surface *s = SDL_GetVideoSurface();
    if (!s || !(s->flags&SDL_FULLSCREEN) || !(s->flags&SDL_OPENGL) || failed) return;
    GLXContext current = glXGetCurrentContext();
    if (!current) return;
    GLint vp[4];
    glGetIntegerv(GL_VIEWPORT,vp);
    int w=s->w, h=s->h, left=vp[0], right=w-vp[2]-left;
    if (debug) {
        static int last[6];
        if (last[0]!=w || last[1]!=h || last[2]!=left || last[3]!=right || last[4]!=vp[1] || last[5]!=vp[3]) {
            fprintf(stderr,"Side art desktop %dx%d, game %dx%d at %d,%d, side widths %d/%d\n",
                w,h,vp[2],vp[3],left,vp[1],left,right);
            last[0]=w; last[1]=h; last[2]=left; last[3]=right; last[4]=vp[1]; last[5]=vp[3];
        }
    }
    if (w<320 || h<200 || left<3 || right<3 || abs(left-right)>2 ||
        vp[2]<w/2 || vp[3]<=0 || vp[3]>h) return;

    GLint program=0, unit=0;
    glGetIntegerv(GL_CURRENT_PROGRAM,&program);
    glGetIntegerv(GL_ACTIVE_TEXTURE,&unit);
    glPushAttrib(GL_ENABLE_BIT|GL_TEXTURE_BIT|GL_VIEWPORT_BIT|GL_CURRENT_BIT|
                 GL_TRANSFORM_BIT|GL_COLOR_BUFFER_BIT);
    if (program) glUseProgram(0);
    if (unit!=GL_TEXTURE0) glActiveTexture(GL_TEXTURE0);
    if (!solid && (context!=current || !picture || !glIsTexture(picture))) {
        context=current;
        if (!upload_picture()) {
            failed=1;
            fprintf(stderr,"Cannot load fullscreen side art; continuing with plain bars.\n");
            goto restore;
        }
    }
    glViewport(0,0,w,h);
    glDisable(GL_BLEND);
    glDisable(GL_ALPHA_TEST);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_STENCIL_TEST);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_CULL_FACE);
    glDisable(GL_LIGHTING);
    glDisable(GL_FOG);
    glColorMask(GL_TRUE,GL_TRUE,GL_TRUE,GL_TRUE);
    if (solid) {
        glDisable(GL_TEXTURE_2D);
        glColor3fv(solid_rgb);
    } else {
        glEnable(GL_TEXTURE_2D);
        glBindTexture(GL_TEXTURE_2D,picture);
        glTexEnvi(GL_TEXTURE_ENV,GL_TEXTURE_ENV_MODE,GL_REPLACE);
        glMatrixMode(GL_TEXTURE);
        glPushMatrix(); glLoadIdentity();
    }
    glMatrixMode(GL_PROJECTION);
    glPushMatrix(); glLoadIdentity(); glOrtho(0,w,h,0,-1,1);
    glMatrixMode(GL_MODELVIEW);
    glPushMatrix(); glLoadIdentity();
    glBegin(GL_QUADS);
    if (solid) {
        rectangle(0,left,h);
        rectangle(w-right,w,h);
    } else {
        panel(0,left,h,0);
        panel(w-right,w,h,1);
    }
    glEnd();
    glPopMatrix();
    glMatrixMode(GL_PROJECTION); glPopMatrix();
    if (!solid) { glMatrixMode(GL_TEXTURE); glPopMatrix(); }
restore:
    if (unit!=GL_TEXTURE0) glActiveTexture(unit);
    if (program) glUseProgram(program);
    glPopAttrib();
}

void SDL_GL_SwapBuffers(void) {
    if (!swap_buffers) {
        swap_buffers = (void(*)(void))dlsym(RTLD_NEXT,"SDL_GL_SwapBuffers");
        debug = getenv("EXODOS_PANEL_DEBUG") != NULL;
        select_color();
    }
    draw_sides();
    if (swap_buffers) swap_buffers();
}
