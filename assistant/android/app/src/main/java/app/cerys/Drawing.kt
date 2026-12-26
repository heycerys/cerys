package app.cerys

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.Shader
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.cbrt
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.random.Random

/** The thread of web/app.js (makeThread) and the core of web/brain.js (BUILDERS.core), drawn for the widgets with the same maths. */
private class Look(val colour: String, val reach: Float, val speed: Float)

private val LOOKS = mapOf(
    "" to Look("brain-node", .34f, 0f), "listening" to Look("brain-node", .16f, .7f), "hearing" to Look("brain-hear", .24f, 1.5f),
    "transcribing" to Look("brain-think", .2f, 2f), "thinking" to Look("brain-think", .3f, 1.1f), "speaking" to Look("brain-speak", .62f, 1.7f),
    "muted" to Look("ink-faint", 0f, 0f), "lost" to Look("danger", 0f, 0f),
)
private val WAITING = Look("ink-faint", .12f, .7f)
private fun look(state: String) = LOOKS[state] ?: WAITING

private fun picture(context: Context, wide: Int, high: Int): Pair<Bitmap, Canvas> {
    val metrics = context.resources.displayMetrics
    val bitmap = Bitmap.createBitmap(metrics, (wide * metrics.density).toInt().coerceAtLeast(1), (high * metrics.density).toInt().coerceAtLeast(1), Bitmap.Config.ARGB_8888)
    return bitmap to Canvas(bitmap).apply { scale(metrics.density, metrics.density) }
}

class Thread26 {
    private var amp = .34f
    private var phase = 1.1
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)

    /** wide and high in dp; dt: seconds since the last picture, 0 for a still one. */
    fun draw(context: Context, wide: Int, high: Int, dt: Float): Bitmap {
        val state = Her.state
        val now = look(state)
        val moving = dt > 0f && now.speed > 0f
        val want = min(1f, now.reach + if (state == "hearing" || state == "listening") Her.level * .8f else 0f)
        amp += (want - amp) * if (dt <= 0f) 1f else min(1f, dt * if (want > amp) 16f else 5f)
        phase += dt * now.speed * 2.4
        val (bitmap, g) = picture(context, wide, high)
        val w = wide.toFloat()
        val mid = high / 2f
        fun x(i: Int, strand: Int) = 5 + (w - 10) * i / (N - 1f) + if (i in 1..N - 2) (JIT[i + strand * N] - .5f) * w / N * .7f else 0f
        fun y(i: Int, strand: Int): Float {
            val at = i / (N - 1.0)
            val wave = sin(at * 9 + phase + strand * .9) * .62 + sin(at * 17 - phase * 1.4 + strand * 2) * .38
            val ends = sin(PI * at)
            return (mid + (if (strand == 1) -1 else 1) * wave * ends * amp * (mid - 7) + (JIT[i + strand * N] - .5) * 5 * ends).toFloat()
        }
        paint.color = Her.colour(context, now.colour)
        paint.style = Paint.Style.STROKE
        for (strand in 0..1) {
            val path = Path().apply { moveTo(x(0, strand), y(0, strand)); for (i in 1 until N) lineTo(x(i, strand), y(i, strand)) }
            paint.alpha = if (strand == 1) 97 else 178
            paint.strokeWidth = if (strand == 1) 1f else 1.4f
            g.drawPath(path, paint)
        }
        paint.alpha = 51
        paint.strokeWidth = 1f
        for (i in 0 until N) {
            val j = i + Math.round(JIT[i] * 8 - 4)
            if (JIT[i + N] > .3f && j in 0 until N) g.drawLine(x(i, 0), y(i, 0), x(j, 1), y(j, 1), paint)
        }
        paint.style = Paint.Style.FILL
        val runs = moving && (state == "thinking" || state == "transcribing")
        for (strand in 0..1) for (i in 0 until N) {
            val spark = if (runs) exp(-((i / N.toDouble() - (phase * .22) % 1.3) * 9).pow(2)).toFloat() else 0f
            paint.alpha = (min(1f, (if (strand == 1) .55f else .95f) + spark) * 255).toInt()
            g.drawCircle(x(i, strand), y(i, strand), 1.3f + JIT[i + strand * N] * 1.3f + spark * 2.4f, paint)
        }
        return bitmap
    }

    private companion object {
        const val N = 26
        val JIT = FloatArray(N * 2) { (abs(sin(it * 12.9898) * 43758.5453) % 1).toFloat() }
    }
}

class Core {
    private var angle = .5
    private var swell = 0f
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)

    fun draw(context: Context, side: Int, dt: Float): Bitmap {
        val state = Her.state
        val now = look(state)
        if (state.isNotEmpty()) angle += dt * (.25 + now.speed * .35)
        val want = if (state.isEmpty()) 0f else min(1f, now.reach + Her.level * .8f)
        swell += (want - swell) * if (dt <= 0f) 1f else min(1f, dt * 6f)
        val (bitmap, g) = picture(context, side, side)
        val mid = side / 2f
        val scale = side * .42f / .82f * (1 + .1f * swell * if (now.speed > 0) sin(angle * 9).toFloat() * .5f + .5f else 0f)
        val grow = side / 110f
        // At rest silver to red, like her icon; while voice chat is on, in the colour of what she is doing.
        val node = Her.colour(context, "brain-node")
        val warm = if (state.isEmpty()) Her.colour(context, "accent") else Her.colour(context, now.colour)
        val heart = if (state.isEmpty()) Her.colour(context, "accent") else warm
        paint.style = Paint.Style.FILL
        paint.shader = RadialGradient(mid, mid, side * .44f, intArrayOf(heart and 0xFFFFFF or (0x80 shl 24), heart and 0xFFFFFF or (0x30 shl 24), heart and 0xFFFFFF), floatArrayOf(0f, .5f, 1f), Shader.TileMode.CLAMP)
        paint.alpha = 255
        g.drawCircle(mid, mid, side * .44f, paint)
        paint.shader = null
        val sinA = sin(angle); val cosA = cos(angle); val sinB = sin(.38); val cosB = cos(.38)
        val at = Array(COUNT) { i ->
            val p = POINTS[i]
            val x = p[0] * cosA + p[2] * sinA
            val z = -p[0] * sinA + p[2] * cosA
            floatArrayOf(x.toFloat(), (p[1] * cosB - z * sinB).toFloat(), (p[1] * sinB + z * cosB).toFloat())
        }
        fun tint(x: Float, y: Float) = mix(warm, node, ((x + y) / 1.7f * .9f + .45f).coerceIn(0f, 1f))
        for ((i, j) in LINKS) {
            val a = at[i]; val b = at[j]
            val front = ((a[2] + b[2]) / 1.64f + 1) / 2
            paint.color = tint((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            paint.alpha = ((.14f + .6f * front.coerceIn(0f, 1f).pow(1.4f)) * 255).toInt()
            paint.strokeWidth = grow * (.45f + .45f * front)
            g.drawLine(mid + a[0] * scale, mid + a[1] * scale, mid + b[0] * scale, mid + b[1] * scale, paint)
        }
        for (p in at) {
            val front = ((p[2] / .82f + 1) / 2).coerceIn(0f, 1f)
            paint.color = mix(0xFFFFFFFF.toInt(), tint(p[0], p[1]), .15f + .45f * front)
            paint.alpha = ((.35f + .65f * front) * 255).toInt()
            g.drawCircle(mid + p[0] * scale, mid + p[1] * scale, grow * (.55f + .85f * front), paint)
        }
        return bitmap
    }

    private companion object {
        const val COUNT = 150
        const val SURFACE = 102                                       // 68% evenly over the sphere, the rest a loose heart inside
        val POINTS: Array<DoubleArray> = Random(7).let { rand ->
            val golden = PI * (3 - sqrt(5.0))
            Array(COUNT) { i ->
                if (i < SURFACE) {
                    val y = 1 - i / (SURFACE - 1.0) * 2
                    val ring = sqrt(maxOf(0.0, 1 - y * y))
                    val r = .82 + (rand.nextDouble() - .5) * .02
                    doubleArrayOf(cos(golden * i) * ring * r, y * r, sin(golden * i) * ring * r)
                } else {
                    val r = .62 * cbrt(rand.nextDouble()); val a = rand.nextDouble() * 2 * PI; val b = acos(2 * rand.nextDouble() - 1)
                    doubleArrayOf(r * sin(b) * cos(a), r * cos(b), r * sin(b) * sin(a))
                }
            }
        }
        val LINKS: List<Pair<Int, Int>> = (0 until COUNT).flatMap { i ->
            (if (i < SURFACE) 0 until SURFACE else SURFACE until COUNT).filter { it != i }
                .sortedBy { j -> (0..2).sumOf { (POINTS[i][it] - POINTS[j][it]).pow(2) } }.take(4).map { min(i, it) to maxOf(i, it) }
        }.distinct()
    }
}
