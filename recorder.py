import cv2
import mss
import numpy as np
import threading
import time
import os
import pyautogui

class ScreenRecorder:
    def __init__(self, fps=15.0):
        self.fps = fps
        self.recording = False
        self.thread = None
        self.out = None
        self.action_text = ""

    def set_action_text(self, text):
        self.action_text = text

    def start_recording(self, task_name="task"):
        """Starts recording the screen in a background thread."""
        self.recording = True
        os.makedirs("recordings", exist_ok=True)
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        # Ensure name doesn't have spaces or extreme characters
        safe_name = "".join(c if c.isalnum() else "_" for c in task_name)[:30]
        filepath = os.path.join("recordings", f"{safe_name}_{timestamp}.mp4")
        
        self.thread = threading.Thread(target=self._record, args=(filepath,))
        self.thread.start()
        print(f"🎥 Started recording to {filepath}")

    def _record(self, filepath):
        """Internal recording loop running in the thread."""
        with mss.mss() as sct:
            monitor = sct.monitors[1] # primary monitor
            width, height = monitor["width"], monitor["height"]
            
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            self.out = cv2.VideoWriter(filepath, fourcc, self.fps, (width, height))
            
            frame_time = 1.0 / self.fps
            
            while self.recording:
                start_time = time.time()
                
                # Capture the screen
                img = sct.grab(monitor)
                frame = np.array(img)
                # mss captures in BGRA; convert to BGR for opencv
                frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
                
                # --- Draw Mouse Cursor (Arrow Pointer Shape) ---
                try:
                    mx, my = pyautogui.position()
                    cx = mx - monitor["left"]
                    cy = my - monitor["top"]

                    # Clean 7-point arrow — hotspot at tip (cx, cy)
                    # Right edge is a perfect 45° diagonal from tip to point 7.
                    # All coordinates are relative offsets in pixels.
                    pts_rel = np.array([
                        [ 0,  0],  # 1. tip (hotspot)
                        [ 0, 28],  # 2. bottom of left (vertical) edge
                        [ 7, 21],  # 3. notch — cuts right from bottom-left
                        [12, 32],  # 4. tail bottom
                        [16, 28],  # 5. tail right side
                        [11, 18],  # 6. notch — cuts back up-left
                        [18, 18],  # 7. right corner of arrowhead
                        # closing line to tip: (18,18)->(0,0) = perfect 45° diagonal ↗
                    ], dtype=np.int32)

                    arrow_pts = pts_rel + np.array([[cx, cy]], dtype=np.int32)

                    # Layer 1: drop shadow (shifted 2px down-right)
                    shadow = arrow_pts + np.array([[2, 2]], dtype=np.int32)
                    cv2.fillPoly(frame, [shadow], (20, 20, 20))

                    # Layer 2: light sky blue fill  (BGR 255,190,80 = RGB 80,190,255)
                    cv2.fillPoly(frame, [arrow_pts], (255, 190, 80))

                    # Layer 3: crisp black outline drawn ON TOP of fill
                    cv2.polylines(frame, [arrow_pts], isClosed=True, color=(0, 0, 0), thickness=2)

                except Exception:
                    pass
                
                # --- Draw Action Text ---
                if self.action_text:
                    font = cv2.FONT_HERSHEY_SIMPLEX
                    font_scale = 1.0
                    thickness = 3
                    text = f"ACTION: {self.action_text}"
                    
                    # Get size to align top right (15% down)
                    (tw, th), baseline = cv2.getTextSize(text, font, font_scale, thickness)
                    
                    padding = 30
                    x = monitor["width"] - tw - padding
                    y = int(monitor["height"] * 0.15)
                    
                    # A semi-transparent black background box
                    overlay = frame.copy()
                    cv2.rectangle(overlay, (x - 15, y - th - 15), (x + tw + 15, y + 15), (0, 0, 0), -1)
                    alpha = 0.6
                    cv2.addWeighted(overlay, alpha, frame, 1 - alpha, 0, frame)
                    
                    # Draw text in bright yellow
                    cv2.putText(frame, text, (x, y), font, font_scale, (0, 255, 255), thickness, cv2.LINE_AA)
                
                if self.out:
                    self.out.write(frame)
                
                # Attempt to maintain target FPS
                elapsed = time.time() - start_time
                sleep_time = frame_time - elapsed
                if sleep_time > 0:
                    time.sleep(sleep_time)

            if self.out:
                self.out.release()

    def stop_recording(self):
        """Stops the recording loop and finalizes the video file."""
        if self.recording:
            self.recording = False
            if self.thread:
                self.thread.join()
            print("🛑 Stopped recording video.")