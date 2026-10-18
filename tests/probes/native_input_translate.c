#include "uu_native_input_translate.h"
#include <assert.h>
#include <stdio.h>
int main(void)
{
    struct uurb_native_events out;
    uurb_x11_input_event in = {.type = UURB_X11_INPUT_KEYBOARD,
        .flags = UURB_KEYEVENTF_SCANCODE, .scan_code = 0x1e};
    assert(uurb_native_translate(&in, &out, NULL));
    assert(out.keyboard && out.count == 2 && out.events[0].code == KEY_A && out.events[0].value == 1);
    in.flags |= UURB_KEYEVENTF_KEYUP;
    assert(uurb_native_translate(&in, &out, NULL) && out.events[0].value == 0);
    in.flags = UURB_KEYEVENTF_SCANCODE | UURB_KEYEVENTF_EXTENDED; in.scan_code = 0x4b;
    assert(uurb_native_translate(&in, &out, NULL) && out.events[0].code == KEY_LEFT);
    in.flags |= UURB_KEYEVENTF_UNICODE;
    assert(!uurb_native_translate(&in, &out, NULL));
    in = (uurb_x11_input_event){.type = UURB_X11_INPUT_MOUSE, .flags = 0xc001, .x = 65535, .y = 0};
    assert(uurb_native_translate(&in, &out, NULL) && !out.keyboard && out.count == 3);
    assert(out.events[0].type == EV_ABS && out.events[0].value == 65535);
    in.x = 65536; in.y = -3;
    assert(uurb_native_translate(&in, &out, NULL) && out.events[0].value == 65535 && out.events[1].value == 0);
    /* A phone tap: absolute button events without MOVE act where the pointer is. */
    in = (uurb_x11_input_event){.type = UURB_X11_INPUT_MOUSE, .flags = 0xc002, .x = 30000, .y = 20000};
    assert(uurb_native_translate(&in, &out, NULL) && out.count == 2);
    assert(out.events[0].type == EV_KEY && out.events[0].code == BTN_LEFT && out.events[0].value == 1);
    in.flags = 0xc004;
    assert(uurb_native_translate(&in, &out, NULL) && out.count == 2 && out.events[0].value == 0);
    in.flags = 0xc008;
    assert(uurb_native_translate(&in, &out, NULL) && out.events[0].code == BTN_RIGHT);
    in = (uurb_x11_input_event){.type = UURB_X11_INPUT_MOUSE, .flags = 1, .x = -7, .y = 9};
    assert(uurb_native_translate(&in, &out, NULL) && out.events[0].type == EV_REL);
    in.flags = 0x800; in.x = in.y = 0; in.data = (uint32_t)-120;
    assert(uurb_native_translate(&in, &out, NULL) && out.events[0].code == REL_WHEEL_HI_RES && out.events[0].value == -120);
    struct uurb_native_scroll scroll = {0};
    uurb_native_scroll_legacy(&out, &scroll);
    assert(out.count == 3 && out.events[1].code == REL_WHEEL && out.events[1].value == -1);
    assert(!scroll.vertical && !scroll.horizontal);
    for (unsigned i = 0; i < 8; ++i) {
        in.data = 15;
        assert(uurb_native_translate(&in, &out, NULL));
        uurb_native_scroll_legacy(&out, &scroll);
        assert(out.events[0].value == 15 && out.events[0].code == REL_WHEEL_HI_RES);
        assert(out.count == (i == 7 ? 3 : 2));
    }
    assert(out.events[1].code == REL_WHEEL && out.events[1].value == 1 && !scroll.vertical);
    in.data = 1; assert(uurb_native_translate(&in, &out, NULL));
    uurb_native_scroll_legacy(&out, &scroll);
    assert(scroll.vertical == 1);
    in.flags = 0x1000; in.data = (uint32_t)-15;
    assert(uurb_native_translate(&in, &out, NULL));
    uurb_native_scroll_legacy(&out, &scroll);
    assert(scroll.vertical == 1 && scroll.horizontal == -15);
    in.flags = 0x800; in.data = (uint32_t)-1;
    assert(uurb_native_translate(&in, &out, NULL));
    uurb_native_scroll_legacy(&out, &scroll);
    assert(!scroll.vertical && scroll.horizontal == -15);
    in.data = 12001; assert(!uurb_native_translate(&in, &out, NULL));
    in.data = 120; in.flags |= 0x80; assert(!uurb_native_translate(&in, &out, NULL));
    in.flags = 0x180; in.data = 3;
    assert(uurb_native_translate(&in, &out, NULL) && out.count == 5);
    in.flags = 0x400; assert(!uurb_native_translate(&in, &out, NULL));
    in = (uurb_x11_input_event){.type = UURB_X11_INPUT_TEXT};
    assert(!uurb_native_translate(&in, &out, NULL));

    /* A pointer confined to one output of a wider workspace.
     *
     * The compositor normalises the raw value over the device range and maps
     * that across the whole workspace, so the device range is this output's
     * share of the workspace and the emitted value is the position inside the
     * output -- in output pixels, which is what the wire's 0..65535 is scaled
     * into. Y here is the full workspace height, so it stays 1:1. */
    const int mouse_move = UURB_MOUSEEVENTF_MOVE | UURB_MOUSEEVENTF_ABSOLUTE;
    struct uurb_native_pointer_map map = {.mapped = 1, .width = 2560, .height = 1600,
                                          .workspace_width = 3243, .workspace_height = 1600};
    const int axis_x = uurb_native_pointer_max(2560, 3243);
    assert(axis_x < 65535);                       /* 2560 of a 3243-wide workspace */
    assert(uurb_native_pointer_max(1600, 1600) == 65535);
    in = (uurb_x11_input_event){.type = UURB_X11_INPUT_MOUSE, .flags = (uint32_t)mouse_move, .x = 65535, .y = 65535};
    assert(uurb_native_translate(&in, &out, &map));
    assert(out.events[0].code == ABS_X && out.events[0].value == 2559);
    assert(out.events[1].code == ABS_Y && out.events[1].value == 1599);
    /* Never past the output's own pixels, whatever the wire says. */
    assert(out.events[0].value < 2560 && out.events[1].value < 1600);
    /* The device range would place the output's far edge where it ends. */
    assert(2560 * 65535 / axis_x <= 3243 && (2560 - 1) * 65535 / axis_x > 0);
    in.x = 0; in.y = 0;
    assert(uurb_native_translate(&in, &out, &map) && out.events[0].value == 0 && out.events[1].value == 0);
    /* Mid-screen is mid-output: the mapping is linear, not offset. */
    in.x = 32768; in.y = 32768;
    assert(uurb_native_translate(&in, &out, &map));
    assert(out.events[0].value == 1280 && out.events[1].value == 800);
    /* Values past the wire range are clamped, never wrapped. */
    in.x = 70000; in.y = -5;
    assert(uurb_native_translate(&in, &out, &map));
    assert(out.events[0].value == 2559 && out.events[1].value == 0);
    /* An output smaller than the workspace on both axes. */
    struct uurb_native_pointer_map small = {.mapped = 1, .width = 1280, .height = 720,
                                            .workspace_width = 3243, .workspace_height = 1600};
    in.x = 65535; in.y = 65535;
    assert(uurb_native_translate(&in, &out, &small));
    assert(out.events[0].value == 1279 && out.events[1].value == 719);
    assert(uurb_native_pointer_max(1280, 3243) < axis_x);
    /* A legacy launcher keeps the historical whole-desktop range. */
    in.x = 65535; in.y = 65535;
    assert(uurb_native_translate(&in, &out, NULL));
    assert(out.events[0].value == 65535 && out.events[1].value == 65535);
    in.x = 200; in.y = 100;
    assert(uurb_native_translate(&in, &out, NULL));
    assert(out.events[0].value == 200 && out.events[1].value == 100);
    puts("native physical input translation checks passed");
    return 0;
}
