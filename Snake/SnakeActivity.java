package local.alpha.snake;

import android.app.Activity;
import android.os.Bundle;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.view.KeyEvent;
import android.view.View;
import java.util.LinkedList;
import java.util.Random;

public final class SnakeActivity extends Activity {
    private Board board;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        board = new Board();
        setContentView(board);
    }

    @Override public boolean dispatchKeyEvent(KeyEvent event) {
        int key = event.getKeyCode();
        // ScalarInput scan codes supplied by the camera's rear controls.
        switch (event.getScanCode()) {
            case 103: key = KeyEvent.KEYCODE_DPAD_UP; break;
            case 108: key = KeyEvent.KEYCODE_DPAD_DOWN; break;
            case 105: key = KeyEvent.KEYCODE_DPAD_LEFT; break;
            case 106: key = KeyEvent.KEYCODE_DPAD_RIGHT; break;
            case 232: key = KeyEvent.KEYCODE_DPAD_CENTER; break;
            case 514: key = KeyEvent.KEYCODE_MENU; break;
        }
        if (event.getAction() == KeyEvent.ACTION_DOWN && board.handleKey(key, event)) return true;
        return super.dispatchKeyEvent(event);
    }

    private final class Board extends View implements Runnable {
        private static final int WIDTH = 24, HEIGHT = 14;
        private final LinkedList<Integer> snake = new LinkedList<Integer>();
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Random random = new Random();
        private int dx, dy, nextX, nextY, food;
        private boolean playing, ended;

        Board() {
            super(SnakeActivity.this);
            setFocusableInTouchMode(true);
            requestFocus();
            reset();
        }

        private void reset() {
            snake.clear();
            for (int x = 10; x >= 8; x--) snake.add(7 * WIDTH + x);
            nextX = dx = 1;
            nextY = dy = 0;
            placeFood();
            ended = false;
        }

        private void placeFood() {
            int available = WIDTH * HEIGHT - snake.size();
            food = -1;
            if (available == 0) return;
            int choice = random.nextInt(available);
            for (int cell = 0; cell < WIDTH * HEIGHT; cell++) {
                if (!snake.contains(cell) && choice-- == 0) {
                    food = cell;
                    return;
                }
            }
        }

        @Override public void run() {
            if (!playing) return;
            dx = nextX;
            dy = nextY;
            int head = snake.getFirst(), x = head % WIDTH + dx, y = head / WIDTH + dy;
            int cell = y * WIDTH + x;
            boolean grows = cell == food;
            if (x < 0 || x >= WIDTH || y < 0 || y >= HEIGHT ||
                    (snake.contains(cell) && (grows || cell != snake.getLast()))) {
                playing = false;
                ended = true;
            } else {
                if (!grows) snake.removeLast();
                snake.addFirst(cell);
                if (grows) placeFood();
                playing = food >= 0;
            }
            invalidate();
            if (playing) postDelayed(this, Math.max(75, 180 - (snake.size() - 3) * 5));
        }

        @Override protected void onDetachedFromWindow() {
            removeCallbacks(this);
            super.onDetachedFromWindow();
        }

        boolean handleKey(int key, KeyEvent event) {
            if (key == KeyEvent.KEYCODE_DPAD_CENTER || key == KeyEvent.KEYCODE_ENTER) {
                if (event.getRepeatCount() != 0) return true;
                if (playing) {
                    playing = false;
                    removeCallbacks(this);
                } else {
                    if (ended || food < 0) reset();
                    playing = true;
                    postDelayed(this, 180);
                }
                invalidate();
                return true;
            }
            int x = 0, y = 0;
            switch (key) {
                case KeyEvent.KEYCODE_DPAD_LEFT: x = -1; break;
                case KeyEvent.KEYCODE_DPAD_RIGHT: x = 1; break;
                case KeyEvent.KEYCODE_DPAD_UP: y = -1; break;
                case KeyEvent.KEYCODE_DPAD_DOWN: y = 1; break;
                case KeyEvent.KEYCODE_MENU: finish(); return true;
                default: return false;
            }
            if (x * dx + y * dy == 0) {
                nextX = x;
                nextY = y;
            }
            return true;
        }

        @Override protected void onDraw(Canvas canvas) {
            canvas.drawColor(0xff101815);
            float unit = Math.min(getWidth() / 26f, getHeight() / 18f);
            canvas.save();
            canvas.translate((getWidth() - WIDTH * unit) / 2f, (getHeight() - HEIGHT * unit) / 2f);
            canvas.scale(unit, unit);
            paint.setColor(0xff24362d);
            canvas.drawRect(0, 0, WIDTH, HEIGHT, paint);
            if (food >= 0) drawCell(canvas, food, 0xffffa745);
            for (int cell : snake) drawCell(canvas, cell, cell == snake.getFirst() ? 0xffd6ff99 : 0xff82cb69);
            paint.setColor(0xfff3f5ef);
            paint.setTextSize(0.95f);
            canvas.drawText("SNAKE     " + (snake.size() - 3), 0, -0.45f, paint);
            canvas.drawText(playing ? "Wheel to steer   •   Center to pause" :
                    food < 0 ? "Board cleared   •   Center to restart" :
                    ended ? "Game over   •   Center to restart" : "Center to play   •   MENU to exit",
                    0, HEIGHT + 1.25f, paint);
            canvas.restore();
        }

        private void drawCell(Canvas canvas, int cell, int color) {
            int x = cell % WIDTH, y = cell / WIDTH;
            paint.setColor(color);
            canvas.drawRect(x + 0.05f, y + 0.05f, x + 0.95f, y + 0.95f, paint);
        }
    }
}
