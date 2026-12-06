package org.openrailfanai.app

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp

/** 核心标志使用用户提供的原始位图；功能图标统一使用固定版本的 Lucide 矢量。 */
@Composable
internal fun RailIcon(name: String, modifier: Modifier = Modifier, tint: Color = NativeColors.blue, semanticTag: String? = null) {
    if (name == "train-logo") {
        Image(
            painter = painterResource(R.drawable.brand_logo),
            contentDescription = null,
            modifier = modifier.testTag(semanticTag ?: "icon-$name"),
        )
        return
    }
    val resource = when (name) {
        "calendar" -> R.drawable.ic_calendar_lucide
        "clock" -> R.drawable.ic_clock_lucide
        "link" -> R.drawable.ic_link_lucide
        "info" -> R.drawable.ic_info_lucide
        "chevron" -> R.drawable.ic_chevron_lucide
        "chevron-down" -> R.drawable.ic_chevron_down_lucide
        "chevron-up" -> R.drawable.ic_chevron_up_lucide
        "chevron-left" -> R.drawable.ic_chevron_left_lucide
        "search" -> R.drawable.ic_search_lucide
        "train-search" -> R.drawable.ic_train_search_lucide
        "person" -> R.drawable.ic_person_lucide
        "cloud-error" -> R.drawable.ic_cloud_error_lucide
        "file" -> R.drawable.ic_file_lucide
        "plus" -> R.drawable.ic_plus_lucide
        "back" -> R.drawable.ic_back_lucide
        "down" -> R.drawable.ic_down_lucide
        "up" -> R.drawable.ic_up_lucide
        "edit" -> R.drawable.ic_edit_lucide
        "trash" -> R.drawable.ic_trash_lucide
        "history" -> R.drawable.ic_history_lucide
        "settings" -> R.drawable.ic_settings_lucide
        "help" -> R.drawable.ic_help_lucide
        "close" -> R.drawable.ic_close_lucide
        "stop" -> R.drawable.ic_stop_lucide
        "send" -> R.drawable.ic_send_lucide
        "check" -> R.drawable.ic_check_lucide
        "warning" -> R.drawable.ic_warning_lucide
        "copy" -> R.drawable.ic_copy_lucide
        "refresh" -> R.drawable.ic_refresh_lucide
        "more" -> R.drawable.ic_more_lucide
        "share" -> R.drawable.ic_share_lucide
        "camera" -> R.drawable.ic_camera_lucide
        "image" -> R.drawable.ic_image_lucide
        "paperclip" -> R.drawable.ic_paperclip_lucide
        "memory" -> R.drawable.ic_memory_lucide
        "sidebar" -> R.drawable.ic_sidebar_lucide
        "chat" -> R.drawable.ic_chat_lucide
        "grid" -> R.drawable.ic_grid_lucide
        "book" -> R.drawable.ic_book_lucide
        "notebook" -> R.drawable.ic_notebook_lucide
        "ticket" -> R.drawable.ic_ticket_lucide
        "train" -> R.drawable.ic_train_lucide
        "station" -> R.drawable.ic_station_lucide
        "route" -> R.drawable.ic_route_lucide
        "map-pin" -> R.drawable.ic_map_pin_lucide
        "map" -> R.drawable.ic_map_lucide
        "swap" -> R.drawable.ic_swap_lucide
        "arrow-right" -> R.drawable.ic_arrow_right_lucide
        "arrow-up-right" -> R.drawable.ic_arrow_up_right_lucide
        "track" -> R.drawable.ic_track_lucide
        "sparkles" -> R.drawable.ic_sparkles_lucide
        "scan" -> R.drawable.ic_scan_lucide
        "scan-text" -> R.drawable.ic_scan_text_lucide
        "monitor" -> R.drawable.ic_monitor_lucide
        "gauge" -> R.drawable.ic_gauge_lucide
        "users" -> R.drawable.ic_users_lucide
        "seat" -> R.drawable.ic_seat_lucide
        "circle" -> R.drawable.ic_circle_lucide
        "circle-dot" -> R.drawable.ic_circle_dot_lucide
        "loader" -> R.drawable.ic_loader_lucide
        "check-plain" -> R.drawable.ic_check_plain_lucide
        "filter" -> R.drawable.ic_filter_lucide
        "sun" -> R.drawable.ic_sun_lucide
        "moon" -> R.drawable.ic_moon_lucide
        "star" -> R.drawable.ic_star_lucide
        "zap" -> R.drawable.ic_zap_lucide
        "flag" -> R.drawable.ic_flag_lucide
        "milestone" -> R.drawable.ic_milestone_lucide
        "waypoints" -> R.drawable.ic_waypoints_lucide
        "binoculars" -> R.drawable.ic_binoculars_lucide
        "sunrise" -> R.drawable.ic_sunrise_lucide
        "aperture" -> R.drawable.ic_aperture_lucide
        "chart" -> R.drawable.ic_chart_lucide
        "radio-tower" -> R.drawable.ic_radio_tower_lucide
        "repeat" -> R.drawable.ic_repeat_lucide
        "compare" -> R.drawable.ic_compare_lucide
        "list" -> R.drawable.ic_list_lucide
        "calendar-days" -> R.drawable.ic_calendar_days_lucide
        "circle-x" -> R.drawable.ic_circle_x_lucide
        "circle-minus" -> R.drawable.ic_circle_minus_lucide
        "external-link" -> R.drawable.ic_external_link_lucide
        "more-vertical" -> R.drawable.ic_more_vertical_lucide
        "house" -> R.drawable.ic_house_lucide
        "signpost" -> R.drawable.ic_signpost_lucide
        "bookmark" -> R.drawable.ic_bookmark_lucide
        "compass" -> R.drawable.ic_compass_lucide
        "timer" -> R.drawable.ic_timer_lucide
        "hourglass" -> R.drawable.ic_hourglass_lucide
        "eye" -> R.drawable.ic_eye_lucide
        "ruler" -> R.drawable.ic_ruler_lucide
        "navigation" -> R.drawable.ic_navigation_lucide
        "clipboard" -> R.drawable.ic_clipboard_lucide
        "sort" -> R.drawable.ic_sort_lucide
        else -> null
    }
    val painter = resource?.let { painterResource(it) }
    Canvas(modifier.testTag(semanticTag ?: "icon-$name")) {
        val s = size.minDimension
        val left = (size.width - s) / 2f
        val top = (size.height - s) / 2f
        fun p(x: Float, y: Float) = Offset(left + x * s, top + y * s)
        if (painter != null) {
            withTransform({ translate(left, top) }) {
                with(painter) { draw(Size(s, s), colorFilter = ColorFilter.tint(tint)) }
            }
        }
    }
}
