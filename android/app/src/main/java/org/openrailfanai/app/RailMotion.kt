package org.openrailfanai.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.ContentTransform
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp

/** 动效词汇：短促、有限、以弹簧为主；遵循系统动画时长缩放，不引入循环动效。 */
internal object RailMotion {
    val sizeSpring = spring<IntSize>(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMediumLow)
    const val FAST = 140
    const val MEDIUM = 220

    /** Push / pop between stacked pages: the incoming page slides a short distance, the outgoing one recedes. */
    fun pageTransition(forward: Boolean): ContentTransform {
        val enterSpec = tween<androidx.compose.ui.unit.IntOffset>(300, easing = FastOutSlowInEasing)
        val exitSpec = tween<androidx.compose.ui.unit.IntOffset>(260, easing = FastOutSlowInEasing)
        return if (forward) {
            (slideInHorizontally(enterSpec) { it / 4 } + fadeIn(tween(220, delayMillis = 40))) togetherWith
                (slideOutHorizontally(exitSpec) { -it / 10 } + fadeOut(tween(160)))
        } else {
            (slideInHorizontally(enterSpec) { -it / 10 } + fadeIn(tween(220))) togetherWith
                (slideOutHorizontally(exitSpec) { it / 4 } + fadeOut(tween(160)))
        }
    }

    /** Sibling tabs: a quick cross-fade with a hint of scale, no lateral travel. */
    fun tabTransition(): ContentTransform =
        (fadeIn(tween(MEDIUM, delayMillis = 60)) + scaleIn(tween(MEDIUM), initialScale = 0.985f)) togetherWith fadeOut(tween(FAST))
}

@Composable
internal fun RailReveal(visible: Boolean, modifier: Modifier = Modifier, spacing: Dp = 0.dp, content: @Composable () -> Unit) {
    AnimatedVisibility(visible, modifier,
        enter = fadeIn(tween(180, delayMillis = 40)) + expandVertically(RailMotion.sizeSpring, expandFrom = Alignment.Top),
        exit = fadeOut(tween(110)) + shrinkVertically(RailMotion.sizeSpring, shrinkTowards = Alignment.Top)) {
        androidx.compose.foundation.layout.Column(verticalArrangement = Arrangement.spacedBy(spacing)) { content() }
    }
}

/** 只改变绘制，不改变最终几何或重建页面状态。 */
@Composable
internal fun Modifier.railEntrance(fromLeft: Boolean = false): Modifier {
    var entered by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { entered = true }
    val progress by animateFloatAsState(if (entered) 1f else 0f,
        if (fromLeft) spring(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMediumLow)
        else tween(260, easing = FastOutSlowInEasing), label = "rail-entrance")
    return graphicsLayer {
        alpha = if (fromLeft) 1f else progress
        if (fromLeft) translationX = -(1f-progress)*size.width
        else translationY = (1f-progress)*10.dp.toPx()
    }
}
