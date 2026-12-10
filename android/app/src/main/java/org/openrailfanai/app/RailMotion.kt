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
    val sizeSpring = spring<IntSize>(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMedium)
    const val FAST = 120
    const val MEDIUM = 190

    /** Push / pop between stacked pages: crisp, responsive lateral glide. */
    fun pageTransition(forward: Boolean): ContentTransform {
        val enterSpec = tween<androidx.compose.ui.unit.IntOffset>(240, easing = FastOutSlowInEasing)
        val exitSpec = tween<androidx.compose.ui.unit.IntOffset>(210, easing = FastOutSlowInEasing)
        return if (forward) {
            (slideInHorizontally(enterSpec) { it / 5 } + fadeIn(tween(180))) togetherWith
                (slideOutHorizontally(exitSpec) { -it / 12 } + fadeOut(tween(140)))
        } else {
            (slideInHorizontally(enterSpec) { -it / 12 } + fadeIn(tween(180))) togetherWith
                (slideOutHorizontally(exitSpec) { it / 5 } + fadeOut(tween(140)))
        }
    }

    /** Sibling tabs: immediate cross-fade with subtle scale, zero artificial delay. */
    fun tabTransition(): ContentTransform =
        (fadeIn(tween(MEDIUM)) + scaleIn(tween(MEDIUM), initialScale = 0.99f)) togetherWith fadeOut(tween(FAST))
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
        if (fromLeft) spring(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMedium)
        else tween(190, easing = FastOutSlowInEasing), label = "rail-entrance")
    return graphicsLayer {
        alpha = if (fromLeft) 1f else progress
        if (fromLeft) translationX = -(1f-progress)*size.width
        else translationY = (1f-progress)*10.dp.toPx()
    }
}
