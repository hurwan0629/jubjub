int32 class_id
string class_name
float32 confidence

# 픽셀 좌표 [x1, y1, x2, y2]
int32[4] bbox

# 깊이를 샘플링한 영역에서 유효한 깊이 픽셀의 비율
float32 depth_sample_ratio

bool has_depth
float32 depth_m

bool has_point_camera
geometry_msgs/Point point_camera
